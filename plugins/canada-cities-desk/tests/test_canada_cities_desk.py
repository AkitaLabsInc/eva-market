"""Canada Cities Desk: manifest, alias/contact/news/CKAN/Socrata/Hub/ODS/
directory/BC Transit parsing, cache, CLI and errors (offline).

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

from canada_cities_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()

CONTACT_HTML = """
<html><head><title>Contact Us | City of Exampleton</title></head><body>
<header><nav><a href="/news/">Example News Navigation Link Text</a></nav></header>
<main><h1>Contact Us</h1><p>Reach the example office below.</p></main>
<footer>
  <p>City of Exampleton<br>12 Example Street, Exampleton, ON A1A 1A1<br>
  Phone: (905) 555-0100<br>Fax: (905) 555-0101<br>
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
<footer><p>12 Example Street, Exampleton, ON A1A 1A1 Phone: (905) 555-0100</p></footer>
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

HEADING_NEWS_HTML = """
<html><body>
<h2>News &amp; Updates</h2>
<h3><a href="/newsroom/story-one">Public Notice: Example Road Closures Starting December 7</a></h3>
<p>Details follow.</p>
<h3><a href="/alerts/holiday-hours">2026-27 Holiday Hours for Example Facilities</a></h3>
</body></html>
"""

NEWSROOM_HTML = """
<html><body><main>
<a href="https://newsroom.calgary.ca/ring-in-the-new-year-with-fireworks-music/">Ring in the New Year With Fireworks And Music Event</a>
<a href="https://newsroom.calgary.ca/city-services-holiday-season-hours/">City Services: Holiday Season 2026 Service Hours</a>
</main></body></html>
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
<a href="https://cityoflondon.perfectmind.com/24415/Clients/BookMe4?widgetId=abc&amp;embed=False">View and register for programs</a></p>
</main></body></html>
"""

CKAN_PAYLOAD = {
    "success": True,
    "result": {
        "count": 40,
        "results": [
            {
                "name": "building-permits-active-permits",
                "title": "Building Permits - Active Permits",
                "notes": "<p>Currently active Building Applications and Permits.</p>",
                "num_resources": 2,
                "metadata_modified": "2027-01-02T10:22:05",
                "organization": {"name": "city-of-toronto", "title": "City of Toronto"},
                "formats": ["CSV", "JSON"],
                "resources": [
                    {"name": "Permits CSV", "format": "CSV", "url": "https://example.org/permits.csv"},
                    {"name": "Bad", "format": "CSV", "url": "javascript:alert(1)"},
                ],
            },
            {
                "name": "example-parks",
                "title": "Example Parks",
                "notes": "Park polygons.",
                "num_resources": 1,
                "metadata_modified": "2026-12-01T00:00:00",
                "organization": {"name": "city-of-toronto"},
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
                "name": "Building Permits", "id": "c2es-76ed",
                "description": "<p>Building permit applications.</p>",
                "attribution": "The City of Calgary",
                "updatedAt": "2027-01-01T19:03:13.000Z",
                "contact_email": "permits@example.org",
            },
            "metadata": {"domain": "data.calgary.ca"},
            "permalink": "https://data.calgary.ca/d/c2es-76ed",
        },
        {"unexpected": True},
    ],
}

CALGARY_RECORDS = [
    {
        "permitnum": "BP2026-00001", "statuscurrent": "Completed",
        "issueddate": "2026-01-02T00:00:00.000", "permittype": "Building",
        "originaladdress": "123 MAIN ST NW",
    },
    {"permitnum": "BP2026-00002", "originaladdress": "9 OTHER RD SE"},
]

EDMONTON_RECORDS = [
    {
        "row_id": "1-693974415", "permit_date": "2026-12-31T00:00:00.000",
        "job_category": "Commercial Final", "address": "4503 - 86 STREET NW",
    },
]

ODS_PAYLOAD = {
    "total_count": 12,
    "results": [
        {
            "dataset_id": "issued-building-permits",
            "metas": {"default": {
                "title": "Issued building permits",
                "description": "<p>Building permits issued by the City.</p>",
                "modified": "2027-01-02T14:50:49+00:00",
            }},
            "alternative_exports": [{"name": "CSV"}, {"name": "JSON"}],
        },
        {
            "dataset_id": "example-parks",
            "metas": {"default": {"title": "Example Parks", "modified": "2026-12-01T00:00:00+00:00"}},
        },
        {"metas": {"default": {"title": "No dataset id here"}}},
    ],
}

DIRECTORY_HTML = """
<html><head><title>Open Data for the City of Exampletown</title></head><body>
<table>
<tr><td><a href="Transportation/Roads_Right_Of_Way.zip">SHP</a></td></tr>
<tr><td><a href="Parks/Example_Parks_KML.kml">KML</a></td></tr>
<tr><td><a href="Docs/notes.txt">Notes</a></td></tr>
<tr><td><a href="Transportation/Roads_Right_Of_Way.zip">SHP duplicate</a></td></tr>
</table>
</body></html>
"""

BCTRANSIT_HTML = """
<html><body>
<h2>Victoria Regional Transit System</h2>
<a href="https://bct.example/gtfs/?operatorIds=11">Static Data</a>
<h2>Kamloops Transit System</h2>
<a href="https://bct.example/gtfs/?operatorIds=46">Static Data</a>
<a href="https://example.org/Kamloops_Transit_System_stops.csv">CSV</a>
<h2>Kelowna Regional Transit System</h2>
<a href="https://example.org/Kelowna_stops.csv">CSV</a>
<table>
<tr><td>Victoria</td><td><a href="https://example.org/Victoria_stops.csv">CSV</a></td></tr>
<tr><td>Kamloops</td><td><ul><li><a href="https://bct.example/gtfs-realtime/alerts.pb?operatorIds=46">Real-time Service Alerts</a></li>
<li><a href="https://example.org/Kamloops_Transit_System_routes.zip">Shapefile</a></li></ul></td></tr>
</table>
</body></html>
"""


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


# ── manifest / privacy ────────────────────────────────────────────────────────


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "canada_digest", "canada_status", "city_info", "city_news",
        "city_opendata", "city_permits", "city_recreation",
    ]
    assert all(tool.toolset == "canada-cities" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: canada-cities-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  cache_ttl_seconds:" in text and "default: 300" in text
    assert "  request_timeout_seconds:" in text and "default: 20" in text
    assert "  socrata_app_token:" in text
    for host in ("toronto.ca", "montreal.ca", "calgary.ca", "edmonton.ca",
                 "vancouver.ca", "ville.quebec.qc.ca", "yellowknife.ca",
                 "whitehorse.ca", "haltonhills.ca", "barrie.ca",
                 "ckan0.cf.opendata.inter.prod-toronto.ca", "donnees.montreal.ca",
                 "data.calgary.ca", "data.edmonton.ca", "api.us.socrata.com",
                 "opendata.vancouver.ca", "openregina.ca",
                 "opendata-mississauga.hub.arcgis.com",
                 "geohub-brampton.opendata.arcgis.com",
                 "discover-milton.hub.arcgis.com", "opendata.london.ca",
                 "opendata.barrie.ca", "opendata.victoria.ca",
                 "data.whitehorse.ca", "www.bctransit.com",
                 "newsroom.calgary.ca"):
        assert host in text
    assert (ROOT / "pyproject.toml").read_text(encoding="utf-8").count("eva-canada-cities-desk") == 1
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    cli_names = sorted(
        item.name for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "canada-cities", "canada-cities digest", "canada-cities info",
        "canada-cities news", "canada-cities opendata",
        "canada-cities permits", "canada-cities recreation",
        "canada-cities status",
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
    assert store_mod.SUPPORTED_SLUGS == [
        "toronto", "montreal", "mississauga", "calgary", "edmonton",
        "quebec-city", "yellowknife", "whitehorse", "brampton", "caledon",
        "milton", "regina", "vancouver", "victoria", "kamloops",
        "halton-hills", "london", "sarnia", "barrie",
    ]
    assert len(store_mod.CITIES) == 19
    for host in ("www.toronto.ca", "toronto.ca", "montreal.ca",
                 "www.ville.quebec.qc.ca", "www.haltonhills.ca",
                 "ckan0.cf.opendata.inter.prod-toronto.ca", "open.toronto.ca",
                 "donnees.montreal.ca", "data.calgary.ca", "data.edmonton.ca",
                 "api.us.socrata.com", "opendata.vancouver.ca",
                 "openregina.ca", "opendata-mississauga.hub.arcgis.com",
                 "data.mississauga.ca", "geohub-brampton.opendata.arcgis.com",
                 "discover-milton.hub.arcgis.com", "opendata.london.ca",
                 "opendata.barrie.ca", "opendata.victoria.ca",
                 "data.whitehorse.ca", "www.bctransit.com",
                 "newsroom.calgary.ca"):
        assert host in store_mod.ALLOWED_HOSTS, host
    portal_types = {c["slug"]: c["portal_type"] for c in store_mod.CITIES}
    assert portal_types == {
        "toronto": "ckan", "montreal": "ckan", "mississauga": "arcgis_hub",
        "calgary": "socrata", "edmonton": "socrata", "quebec-city": "none",
        "yellowknife": "none", "whitehorse": "directory",
        "brampton": "arcgis_hub", "caledon": "none", "milton": "arcgis_hub",
        "regina": "ckan", "vancouver": "ods", "victoria": "arcgis_hub",
        "kamloops": "bctransit", "halton-hills": "none",
        "london": "arcgis_hub", "sarnia": "none", "barrie": "arcgis_hub",
    }
    by_slug = {c["slug"]: c for c in store_mod.CITIES}
    assert by_slug["toronto"]["ckan_org"] == "city-of-toronto"
    assert by_slug["montreal"]["ckan_org"] == "ville-de-montreal"
    assert by_slug["regina"]["ckan_org"] == "city-of-regina"
    assert by_slug["calgary"]["socrata_permits"]["dataset"] == "c2es-76ed"
    assert by_slug["edmonton"]["socrata_permits"]["dataset"] == "24uj-dj8v"
    assert by_slug["kamloops"]["news_url"].startswith("https://www.kamloops.ca/")
    assert by_slug["calgary"]["news_url"] == "https://newsroom.calgary.ca/"


def test_city_aliases_and_unknown_city():
    store_mod = submodule("store")
    cases = {
        "toronto": "toronto", "Toronto": "toronto", "city of toronto": "toronto",
        "toronto.ca": "toronto", "Montreal": "montreal", "MTL": "montreal",
        "Mississauga": "mississauga", "Calgary": "calgary", "YYC": "calgary",
        "Edmonton": "edmonton", "quebec-city": "quebec-city",
        "Québec": "quebec-city", "quebec city": "quebec-city",
        "Ville de Québec": "quebec-city", "Yellowknife": "yellowknife",
        "YK": "yellowknife", "Whitehorse": "whitehorse",
        "Brampton": "brampton", "Caledon": "caledon", "Milton": "milton",
        "Regina": "regina", "Vancouver": "vancouver", "YVR": "vancouver",
        "Victoria": "victoria", "Kamloops": "kamloops",
        "Halton Hills": "halton-hills", "Georgetown": "halton-hills",
        "haltonhills.ca": "halton-hills", "London": "london",
        "Sarnia": "sarnia", "Barrie": "barrie",
    }
    for given, slug in cases.items():
        assert store_mod.resolve_city(given)["slug"] == slug, given
    with pytest.raises(store_mod.CanadaError) as info:
        store_mod.resolve_city("atlantis")
    assert info.value.reason == "unknown_city"
    assert info.value.supported_cities == store_mod.SUPPORTED_SLUGS
    assert "toronto" in str(info.value) and "barrie" in str(info.value)
    # Niagara cities are not this plugin's cities: clean unknown error.
    with pytest.raises(store_mod.CanadaError) as info2:
        store_mod.resolve_city("St. Catharines")
    assert info2.value.reason == "unknown_city"


# ── contact parsing ───────────────────────────────────────────────────────────


def test_parse_contact_html_unit():
    store_mod = submodule("store")
    parsed = store_mod.parse_contact_html(CONTACT_HTML)
    assert parsed["page_title"] == "Contact Us | City of Exampleton"
    assert parsed["address"] == "12 Example Street, Exampleton, ON A1A 1A1"
    assert parsed["phone"] == "(905) 555-0100"
    assert parsed["fax"] == "(905) 555-0101"
    assert parsed["email"] == "cityhall@example.org"
    assert parsed["hours"] == "Monday to Friday 8:30 a.m. to 4:30 p.m."


def test_city_info_from_contact_page(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"toronto.ca/contact-us/": CONTACT_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("toronto")
    assert result["ok"] is True
    assert result["city"] == "toronto"
    assert result["address"] == "12 Example Street, Exampleton, ON A1A 1A1"
    assert result["phone"] == "(905) 555-0100"
    assert result["email"] == "cityhall@example.org"
    assert result["hours"] == "Monday to Friday 8:30 a.m. to 4:30 p.m."
    assert result["source_url"] == "https://www.toronto.ca/contact-us/"
    assert calls[0][0] == "https://www.toronto.ca/contact-us/"
    assert calls[0][1]["User-Agent"].startswith("EvaCanadaCities/0.1")


def test_city_info_homepage_fallback_fills_missing(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({
        "mississauga.ca/contact-us/": BARE_HTML,
        "www.mississauga.ca/": CONTACT_HTML,
    })
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("city of mississauga")
    assert result["phone"] == "(905) 555-0100"
    assert result["address"] == "12 Example Street, Exampleton, ON A1A 1A1"
    assert len(result["source_urls"]) == 2
    assert "homepage" in result["note"]


def test_city_info_all_null_never_guessed(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"/": BARE_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("caledon")
    assert result["address"] is None
    assert result["phone"] is None
    assert result["email"] is None
    assert result["hours"] is None


def test_unknown_city_tool_error_details(tmp_path):
    tools_mod = submodule("tools")
    result = tools_mod.info(_services(tmp_path), tools_mod.CityInfoParams(city="atlantis"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unknown_city"
    assert "toronto" in result.details["supported_cities"]


# ── news parsing ──────────────────────────────────────────────────────────────


def test_news_listing_anchors_dedupe_and_date(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"toronto.ca/news/": NEWS_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("toronto")
    assert result["ok"] is True
    assert result["city"] == "toronto"
    assert result["source_url"] == "https://www.toronto.ca/news/"
    titles = [n["title"] for n in result["news"]]
    assert titles == ["First Story Announced For Exampleton", "Second Story Details For Exampleton"]
    first = result["news"][0]
    assert first["url"] == "https://example.org/news/posts/first-story-announced/"
    assert first["date"] == "2026-12-30"
    assert calls[0][0] == "https://www.toronto.ca/news/"


def test_news_heading_listing(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"london.ca/newsroom": HEADING_NEWS_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("London", limit=10)
    titles = [n["title"] for n in result["news"]]
    assert titles == [
        "Public Notice: Example Road Closures Starting December 7",
        "2026-27 Holiday Hours for Example Facilities",
    ]
    assert result["news"][0]["url"] == "https://london.ca/newsroom/story-one"
    assert result["news"][0]["date"] is None


def test_news_calgary_newsroom_root_links(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"newsroom.calgary.ca/": NEWSROOM_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("calgary")
    titles = [n["title"] for n in result["news"]]
    assert titles == [
        "Ring in the New Year With Fireworks And Music Event",
        "City Services: Holiday Season 2026 Service Hours",
    ]
    assert calls[0][0] == "https://newsroom.calgary.ca/"


def test_news_rss_feed(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"regina.ca/news/": RSS_XML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("regina", limit=10)
    assert [n["title"] for n in result["news"]] == ["Feed Story One & More", "Feed Story Two"]
    assert result["news"][0]["date"] == "2026-12-29"
    assert result["news"][0]["excerpt"] == "First feed item."


def test_news_empty_listing_not_invented(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"barrie.ca/news": BARE_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("barrie")
    assert result["count"] == 0 and result["news"] == []
    assert "never invented" in result["note"]


def test_news_limit_clamped_and_invalid(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"regina.ca/news/": RSS_XML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    assert store.news("regina", limit=999)["limit"] == 25
    with pytest.raises(store_mod.CanadaError) as info:
        store.news("regina", limit=True)
    assert info.value.reason == "invalid_limit"


# ── recreation ────────────────────────────────────────────────────────────────


def test_recreation_london_perfectmind_extraction_and_hub_facilities(tmp_path):
    store_mod = submodule("store")

    def route(url):
        if "opendata.london.ca/api/search" in url:
            return HUB_PAYLOAD
        return REC_LANDING_HTML

    fetch, calls = _fetcher({
        "opendata.london.ca/api/search": route,
        "programs-courses-registration": route,
    })
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.recreation("london", limit=10)
    assert result["ok"] is True
    assert result["registration_portal_url"].startswith(
        "https://cityoflondon.perfectmind.com/24415/Clients/BookMe4"
    )
    assert result["account_required"] is True
    assert "never" in result["account_note"]
    names = [f["name"] for f in result["facility_highlights"]]
    assert names == ["Example Recreation Centre"]
    # Bounded Hub search only; the portal host itself is never fetched.
    hub_calls = [u for u, _h in calls if "opendata.london.ca" in u]
    assert len(hub_calls) == 1
    assert "q=facility" in hub_calls[0] and "limit=20" in hub_calls[0]
    assert not any("perfectmind.com" in u for u, _h in calls)


def test_recreation_static_portal_fallback_and_empty_facilities(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})  # every fetch fails
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.recreation("regina")
    assert result["registration_portal_url"] == "https://ca.apm.activecommunities.com/regina/"
    assert result["facility_highlights"] == []
    assert "recreation_landing" in result["errors"]
    assert result["partial"] is True


# ── permits: Socrata records + CKAN/ODS/Hub datasets ─────────────────────────


def test_permits_calgary_socrata_records_and_token_never_echoed(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({
        "data.calgary.ca/resource/c2es-76ed.json": CALGARY_RECORDS,
    })
    store = store_mod.CanadaCitiesStore(
        _services(tmp_path, socrata_app_token="SECRET-TOKEN-123"),
        fetcher=fetch, clock=lambda: NOW,
    )
    result = store.permits("calgary", query="main")
    assert result["deep_link_only"] is True
    assert result["portal_type"] == "socrata"
    assert result["socrata_dataset"] == "c2es-76ed"
    assert result["query"] == "main"
    assert result["permit_record_count"] == 2
    first = result["permit_records"][0]
    assert first == {
        "number": "BP2026-00001", "address": "123 MAIN ST NW",
        "status": "Completed", "date": "2026-01-02T00:00:00.000", "type": "Building",
    }
    assert result["datasets"][0]["name"] == "c2es-76ed"
    assert result["datasets"][0]["source"] == "socrata"
    called_url, called_headers = calls[0]
    assert "$limit=10" in urllib.parse.unquote(called_url)
    assert "issueddate+DESC" in called_url
    assert "upper%28originaladdress%29" in called_url and "%25MAIN%25" in called_url
    assert called_headers.get("X-App-Token") == "SECRET-TOKEN-123"
    blob = _json_module.dumps(result)
    assert "SECRET-TOKEN-123" not in blob
    assert "SECRET-TOKEN-123" not in result["permits_api_url"]


def test_permits_edmonton_socrata_no_status_field(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"data.edmonton.ca/resource/24uj-dj8v.json": EDMONTON_RECORDS})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.permits("Edmonton")
    assert result["permit_records"][0]["address"] == "4503 - 86 STREET NW"
    assert result["permit_records"][0]["status"] is None
    assert result["permit_records"][0]["date"] == "2026-12-31T00:00:00.000"
    assert "$where" not in calls[0][0]  # no query -> no address filter
    assert "permit_date+DESC" in calls[0][0]


def test_permits_toronto_ckan_filter(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/package_search": CKAN_PAYLOAD})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.permits("toronto")
    assert result["permit_search_url"] == (
        "https://www.toronto.ca/services-payments/building-construction/building-permit/"
    )
    assert [d["name"] for d in result["datasets"]] == ["building-permits-active-permits"]
    assert result["datasets"][0]["formats"] == ["CSV", "JSON"]
    assert result["datasets"][0]["url"] == (
        "https://open.toronto.ca/dataset/building-permits-active-permits"
    )
    assert len(result["datasets"][0]["resources"]) == 1  # javascript: dropped
    called = calls[0][0]
    assert "organization%3Acity-of-toronto" in called
    assert "permits" in _q(called)["q"][0]


def test_permits_vancouver_ods_and_sarnia_none(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"opendata.vancouver.ca/api/explore/v2.1/catalog": ODS_PAYLOAD})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    van = store.permits("vancouver")
    assert [d["name"] for d in van["datasets"]] == ["issued-building-permits"]
    assert van["datasets"][0]["source"] == "ods"
    sarnia = store.permits("sarnia")
    assert sarnia["datasets"] == [] and sarnia["permit_records"] == []
    assert sarnia["portal_type"] == "none"
    assert "no verified searchable open-data API" in sarnia["note"]


# ── open data: unified normalizer across portal types ────────────────────────


def test_opendata_toronto_ckan_unified(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/package_search": CKAN_PAYLOAD})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("toronto", query="permits", limit=5)
    assert result["portal_type"] == "ckan"
    assert result["ckan"]["organization"] == "city-of-toronto"
    assert result["ckan"]["count"] == 40
    assert result["dataset_count"] == 2
    top = result["datasets"][0]
    assert top["title"] == "Building Permits - Active Permits"
    assert top["organization"] == "City of Toronto"
    assert top["updated"] == "2027-01-02T10:22:05"
    assert top["formats"] == ["CSV", "JSON"]
    assert top["source"] == "ckan"
    assert "organization%3Acity-of-toronto" in calls[0][0]
    assert "q=organization%3Acity-of-toronto+permits" in calls[0][0]


def test_opendata_calgary_socrata_catalog(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.us.socrata.com/api/catalog/v1": SOCRATA_CATALOG_PAYLOAD})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("calgary", query="permits", limit=5)
    assert result["portal_type"] == "socrata"
    assert result["socrata"]["count"] == 99
    assert result["datasets_total"] == 99
    top = result["datasets"][0]
    assert top["title"] == "Building Permits"
    assert top["name"] == "c2es-76ed"
    assert top["organization"] == "The City of Calgary"
    assert top["url"] == "https://data.calgary.ca/d/c2es-76ed"
    assert top["updated"] == "2027-01-01T19:03:13.000Z"
    assert top["formats"] == ["CSV", "JSON", "XML"]
    called = calls[0][0]
    assert "domains=data.calgary.ca" in called and "q=permits" in called


def test_opendata_vancouver_ods_unified(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"opendata.vancouver.ca/api/explore/v2.1/catalog/datasets": ODS_PAYLOAD})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("vancouver", query="permit", limit=5)
    assert result["portal_type"] == "ods"
    assert result["ods"]["count"] == 12
    assert result["dataset_count"] == 2
    top = result["datasets"][0]
    assert top["title"] == "Issued building permits"
    assert top["url"] == "https://opendata.vancouver.ca/explore/dataset/issued-building-permits/"
    assert top["formats"] == ["CSV", "JSON"]
    assert 'where=search%28%22permit%22%29' in calls[0][0]


def test_opendata_mississauga_hub_unified(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"opendata-mississauga.hub.arcgis.com/api/search": HUB_PAYLOAD})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("mississauga", query="libraries", limit=5)
    assert result["portal_type"] == "arcgis_hub"
    assert result["hub_count"] == 2
    assert result["dataset_count"] == 2
    top = result["datasets"][0]
    assert top["title"] == "Example Recreation Centre"
    assert top["organization"] == "opendata@example.org"
    assert top["type"] == "Feature Service"
    assert top["formats"] == ["FEATURE SERVICE"]
    assert result["datasets"][1]["url"].startswith(
        "https://opendata-mississauga.hub.arcgis.com/datasets/def456_0"
    )
    assert "q=libraries" in calls[0][0]


def test_opendata_whitehorse_directory(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"data.whitehorse.ca/": DIRECTORY_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("whitehorse")
    assert result["portal_type"] == "directory"
    assert result["dataset_count"] == 2
    titles = [(d["title"], d["formats"]) for d in result["datasets"]]
    assert titles == [("Roads Right Of Way", ["SHP (ZIP)"]), ("Example Parks KML", ["KML"])]
    assert result["datasets"][0]["url"] == "https://data.whitehorse.ca/Transportation/Roads_Right_Of_Way.zip"
    assert result["datasets"][0]["source"] == "directory"
    filtered = store.opendata("whitehorse", query="parks")
    assert [d["title"] for d in filtered["datasets"]] == ["Example Parks KML"]


def test_opendata_kamloops_bctransit(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"www.bctransit.com/open-data/": BCTRANSIT_HTML})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("kamloops")
    assert result["portal_type"] == "bctransit"
    assert calls[0][0] == "https://www.bctransit.com/open-data/"
    assert [d["title"] for d in result["datasets"]] == [
        "Kamloops — Real-time Service Alerts",
        "Kamloops — Shapefile",
        "Kamloops Transit System — Static Data",
        "Kamloops Transit System — CSV",
    ]
    assert all(d["organization"] == "BC Transit" for d in result["datasets"])


def test_opendata_no_api_city_is_explicit_empty(tmp_path):
    store_mod = submodule("store")

    def fetch(url, headers):
        raise AssertionError("no configured source must not be fetched")

    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("quebec-city", query="anything")
    assert result["ok"] is True
    assert result["portal"]["configured"] is False
    assert result["portal_type"] == "none"
    assert result["datasets"] == [] and result["dataset_count"] == 0
    assert result["portal"]["landing_url"] == "https://donnees.ville.quebec.qc.ca/"
    assert "No searchable open-data API was verified" in result["note"]


def test_opendata_all_sources_fail_raises(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.CanadaError) as info:
        store.opendata("toronto")
    assert info.value.reason == "network"


# ── cache / refusal / http errors ─────────────────────────────────────────────


def test_cache_hit_then_stale_on_refresh_failure(tmp_path):
    store_mod = submodule("store")
    state = {"now": NOW, "fail": False, "calls": 0}

    def fetch(url, headers):
        state["calls"] += 1
        if state["fail"]:
            raise RuntimeError("boom")
        return RSS_XML

    store = store_mod.CanadaCitiesStore(
        _services(tmp_path), fetcher=fetch, clock=lambda: state["now"]
    )
    first = store.news("regina")
    assert first["cached"] is False and first["count"] == 2
    second = store.news("regina")
    assert second["cached"] is True and second["stale"] is False
    assert state["calls"] == 1
    state["now"] = NOW + 301
    state["fail"] = True
    stale = store.news("regina")
    assert stale["stale"] is True and stale["cached"] is True
    assert "cache_error" in stale


def test_cache_disabled_refetches(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"regina.ca/news/": RSS_XML})
    store = store_mod.CanadaCitiesStore(
        _services(tmp_path, cache_ttl_seconds=0), fetcher=fetch, clock=lambda: NOW
    )
    store.news("regina")
    store.news("regina")
    assert len([u for u, _h in calls if "regina.ca/news/" in u]) == 2


def test_allowed_hosts_refusal():
    store_mod = submodule("store")
    store = store_mod.CanadaCitiesStore(None, fetcher=lambda url, headers: (_ for _ in ()).throw(AssertionError("must not fetch")))
    for url in ("https://evil.example.org/x", "http://www.toronto.ca/x",
                "https://cityoflondon.perfectmind.com/24415/Clients/BookMe4"):
        with pytest.raises(store_mod.CanadaError) as info:
            store._fetch_bytes("test", url, accept="text/html")
        assert info.value.reason == "refused", url


def test_http_status_mapping_via_fake_services(tmp_path):
    store_mod = submodule("store")
    fake = FakeHttp([("toronto.ca/news/", (429, "slow down"))])
    store = store_mod.CanadaCitiesStore(_services(tmp_path, fake), clock=lambda: NOW)
    with pytest.raises(store_mod.CanadaError) as info:
        store.news("toronto")
    assert info.value.reason == "rate_limited"

    fake404 = FakeHttp([("toronto.ca/news/", (404, "nope"))])
    store404 = store_mod.CanadaCitiesStore(_services(tmp_path, fake404), clock=lambda: NOW)
    with pytest.raises(store_mod.CanadaError) as info404:
        store404.news("toronto")
    assert info404.value.reason == "not_found"


# ── digest + status ───────────────────────────────────────────────────────────


def test_digest_partial_failure_labelled(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({
        "toronto.ca/news/": RSS_XML,
        "regina.ca/news/": NEWS_HTML,
    })
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.digest(limit_per_city=2)
    assert result["ok"] is True
    assert result["partial"] is True
    assert result["cities_ok"] == 2
    assert result["total_items"] == 4
    by_slug = {s["city"]: s for s in result["cities"]}
    assert by_slug["toronto"]["count"] == 2
    assert by_slug["yellowknife"]["ok"] is False
    assert by_slug["yellowknife"]["error"]
    assert set(result["errors"]) == set(store_mod.SUPPORTED_SLUGS) - {"toronto", "regina"}


def test_digest_all_fail_raises(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})
    store = store_mod.CanadaCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.CanadaError) as info:
        store.digest()
    assert info.value.reason == "network"


def test_status_matrix_with_one_failure(tmp_path):
    store_mod = submodule("store")
    routes = {
        "package_search": CKAN_PAYLOAD,
        "api.us.socrata.com/api/catalog": SOCRATA_CATALOG_PAYLOAD,
    }
    for city in store_mod.CITIES:
        if city["slug"] == "barrie":
            continue
        routes[city["domain"] + "/"] = HOMEPAGE_HTML
    fetch, _calls = _fetcher(routes)
    store = store_mod.CanadaCitiesStore(
        _services(tmp_path, socrata_app_token="SECRET-TOKEN-123"),
        fetcher=fetch, clock=lambda: NOW,
    )
    result = store.status()
    assert result["ok"] is True
    assert result["summary"]["total"] == 19
    assert result["summary"]["reachable"] == 18
    assert result["summary"]["unreachable"] == 1
    assert result["summary"]["by_portal_type"] == {
        "ckan": 3, "arcgis_hub": 6, "socrata": 2, "none": 5,
        "directory": 1, "ods": 1, "bctransit": 1,
    }
    assert result["summary"]["with_searchable_api"] == 13
    by_slug = {r["slug"]: r for r in result["cities"]}
    assert by_slug["barrie"]["reachable"] is False
    assert by_slug["barrie"]["error"]
    assert by_slug["toronto"]["phone_found"] is True
    assert by_slug["toronto"]["ckan_dataset_count"] == 40
    assert by_slug["calgary"]["socrata_dataset_count"] == 99
    assert by_slug["quebec-city"]["portal_type"] == "none"
    assert by_slug["quebec-city"]["ckan_dataset_count"] is None
    assert result["settings"] == {
        "cache_ttl_seconds": 300,
        "request_timeout_seconds": 20,
        "socrata_app_token_configured": True,
    }
    assert "SECRET-TOKEN-123" not in _json_module.dumps(result)


# ── tool handlers + params ────────────────────────────────────────────────────


def test_tool_handlers_toolerror_and_params(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def limited(self, *args, **kwargs):
        raise store_mod.CanadaError("Toronto news: rate limited (HTTP 429).", reason="rate_limited")

    monkeypatch.setattr(store_mod.CanadaCitiesStore, "news", limited)
    result = tools_mod.news(services, tools_mod.CityNewsParams(city="toronto"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for method_name, handler, call in (
        ("status", tools_mod.status, (services,)),
        ("info", tools_mod.info, (services, tools_mod.CityInfoParams(city="toronto"))),
        ("recreation", tools_mod.recreation, (services, tools_mod.RecreationParams(city="toronto"))),
        ("permits", tools_mod.permits, (services, tools_mod.CityPermitsParams(city="toronto"))),
        ("opendata", tools_mod.opendata, (services, tools_mod.OpenDataParams(city="toronto"))),
        ("digest", tools_mod.digest, (services, tools_mod.DigestParams())),
    ):
        monkeypatch.setattr(store_mod.CanadaCitiesStore, method_name, kaboom)
        out = handler(*call)
        assert isinstance(out, ToolError) and out.details["reason"] == "error", method_name

    from pydantic import ValidationError

    assert tools_mod.CityNewsParams(city="toronto").limit == 5
    assert tools_mod.RecreationParams(city="toronto").limit == 10
    assert tools_mod.CityPermitsParams(city="toronto").query == ""
    assert tools_mod.OpenDataParams(city="toronto").query == ""
    assert tools_mod.DigestParams().limit_per_city == 3
    with pytest.raises(ValidationError):
        tools_mod.CityNewsParams(city="toronto", limit=0)
    with pytest.raises(ValidationError):
        tools_mod.CityNewsParams(city="toronto", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.RecreationParams(city="toronto", limit=21)
    with pytest.raises(ValidationError):
        tools_mod.OpenDataParams(city="toronto", query="x" * 301)
    with pytest.raises(ValidationError):
        tools_mod.CityPermitsParams(city="toronto", query="x" * 301)
    with pytest.raises(ValidationError):
        tools_mod.CityInfoParams(city="")
    with pytest.raises(ValidationError):
        tools_mod.DigestParams(limit_per_city=11)


# ── CLI ───────────────────────────────────────────────────────────────────────


def _all_routes():
    routes = [
        ("package_search", (200, CKAN_PAYLOAD)),
        ("api.us.socrata.com/api/catalog", (200, SOCRATA_CATALOG_PAYLOAD)),
        ("data.calgary.ca/resource/c2es-76ed", (200, CALGARY_RECORDS)),
        ("data.edmonton.ca/resource/24uj-dj8v", (200, EDMONTON_RECORDS)),
        ("opendata.vancouver.ca/api/explore/v2.1/catalog", (200, ODS_PAYLOAD)),
        ("opendata-mississauga.hub.arcgis.com/api/search", (200, HUB_PAYLOAD)),
        ("opendata.london.ca/api/search", (200, HUB_PAYLOAD)),
        ("data.whitehorse.ca/", (200, DIRECTORY_HTML)),
        ("www.bctransit.com/open-data/", (200, BCTRANSIT_HTML)),
        ("toronto.ca/contact-us/", (200, CONTACT_HTML)),
        ("mississauga.ca/recreation-and-sports/", (200, REC_LANDING_HTML)),
        ("toronto.ca/news/", (200, RSS_XML)),
        ("regina.ca/news/", (200, NEWS_HTML)),
    ]
    store_mod = submodule("store")
    for city in store_mod.CITIES:
        routes.append((city["news_url"], (200, NEWS_HTML)))
        routes.append((city["domain"] + "/", (200, HOMEPAGE_HTML)))
    return routes


def test_cli_commands_and_json_everywhere(tmp_path):
    module = load_package()
    services = _services(tmp_path, FakeHttp(_all_routes()))
    ctx = CliContext(plugin_id="canada-cities-desk", services=services)

    root = _cli_handler(module, "canada-cities")(ctx, {})
    assert root.status == 0
    for name in ("status", "info", "news", "recreation", "permits", "opendata", "digest"):
        assert f"canada-cities {name}" in root.text
    assert "toronto" in root.text and "barrie" in root.text

    checks = {
        "canada-cities status": ({}, "Canada Cities:", ["cities", "summary"]),
        "canada-cities info": ({"city": "toronto"}, "City of Toronto", ["address", "phone", "hours"]),
        "canada-cities news": ({"city": "toronto", "limit": 2}, "City of Toronto news: 2", ["news"]),
        "canada-cities recreation": ({"city": "mississauga"}, "facility highlights: 1", ["facility_highlights", "registration_portal_url"]),
        "canada-cities permits": ({"city": "calgary", "query": "main"}, "live permit records: 2", ["datasets", "permit_records", "permit_search_url"]),
        "canada-cities opendata": ({"city": "toronto", "limit": 5}, "open data", ["datasets", "portal"]),
        "canada-cities digest": ({"limit_per_city": 1}, "cities digest", ["cities", "total_items"]),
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

    info_cmd = _cli_handler(module, "canada-cities info")
    assert "555-0100" in info_cmd(ctx, {"city": "Toronto"}).text  # parsed live from fixture
    missing = info_cmd(ctx, {})
    assert missing.status == 1 and "toronto" in missing.text
    unknown = info_cmd(ctx, {"city": "atlantis"})
    assert unknown.status == 1 and "Unknown city" in unknown.text

    news_cmd = _cli_handler(module, "canada-cities news")
    bad_limit = news_cmd(ctx, {"city": "toronto", "limit": 999})
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗")

    digest_cmd = _cli_handler(module, "canada-cities digest")
    bad_digest_limit = digest_cmd(ctx, {"limit_per_city": 99})
    assert bad_digest_limit.status == 1 and bad_digest_limit.text.startswith("✗")


def test_cli_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path, FakeHttp(_all_routes()))
    ctx = CliContext(plugin_id="canada-cities-desk", services=services)

    def boom(self, *args, **kwargs):
        raise store_mod.CanadaError("Toronto news: network error.", reason="network")

    monkeypatch.setattr(store_mod.CanadaCitiesStore, "news", boom)
    failed = _cli_handler(module, "canada-cities news")(ctx, {"city": "toronto"})
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "network" in failed.text
