"""Niagara Cities Desk: manifest, alias/contact/news/CKAN/Hub/ArcGIS parsing,
cache, CLI and errors (offline).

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
from hermes_sdk import CliContext, HttpError, HttpResponse, ToolError
from hermes_sdk.testing import FakeServices

from niagara_cities_desk_test_support import ROOT, load_package, submodule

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
<h3><a href="/council-administration/news-updates/story-one">Public Notice: Example Road Closures Starting December 7</a></h3>
<p>Details follow.</p>
<h3><a href="/alerts/holiday-hours">2026-27 Holiday Hours for Example Facilities</a></h3>
</body></html>
"""

SUFFIX_NEWS_HTML = """
<html><body><ul>
<li><a href="/news/post/outdoor-rink-update/">Outdoor Rink Update: Tentative Opening Date - December 30, 2026</a></li>
<li><a href="/news/post/road-update/">Road Closure Update: Example Road South - December 18, 2026</a></li>
</ul></body></html>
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
<a href="https://anc.ca.apm.activecommunities.com/welland/home?onlineSiteId=0&amp;from_original_cui=true">Active in Welland registration</a></p>
</main></body></html>
"""

CKAN_PAYLOAD = {
    "success": True,
    "result": {
        "count": 15,
        "results": [
            {
                "name": "building-permits-public",
                "title": "Building Permits Public",
                "notes": "<p>City Building Permits updated nightly.</p>",
                "num_resources": 2,
                "metadata_modified": "2026-12-21T15:49:03",
                "organization": {"name": "city-of-st-catharines", "title": "City of St. Catharines"},
                "resources": [
                    {"name": "Permits CSV", "format": "CSV", "url": "https://niagaraopendata.ca/dataset/building-permits-public/resource/csv/download/permits.csv"},
                    {"name": "Bad", "format": "CSV", "url": "javascript:alert(1)"},
                ],
            },
            {
                "name": "ontario-511-events-public",
                "title": "Ontario 511 Events Public",
                "notes": "Ontario 511 events layer.",
                "num_resources": 1,
                "metadata_modified": "2026-12-01T00:00:00",
                "organization": {"name": "city-of-st-catharines"},
                "resources": [{"name": "Web Page", "format": "Web Page", "url": "https://example.org/511"}],
            },
            {
                "name": "urban-boundary",
                "title": "Urban Boundary",
                "notes": "Boundary polygons.",
                "num_resources": 3,
                "metadata_modified": "2026-11-09T20:00:06",
                "organization": {"name": "city-of-st-catharines"},
                "resources": [],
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
                "id": "abc123", "title": "Example Libraries", "name": "Example_Libraries",
                "type": "Feature Service", "snippet": "Locations of example libraries.",
                "url": "https://example.org/arcgis/Example_Libraries/FeatureServer",
                "modified": 1767225600000, "owner": "opendata@example.org",
            },
        },
        {
            "id": "def456",
            "properties": {"id": "def456", "title": "Example Parks", "type": "Feature Service"},
        },
        {"id": "ghi789", "properties": {"id": "ghi789"}},
    ],
}

FACILITIES_PAYLOAD = {
    "features": [
        {"attributes": {"OBJECTID": 1, "Type": "Arts and Culture", "SubType": "Library",
                        "Name": "Example Central Library", "Address": "1 Library Sq",
                        "URL": "https://example.org/library"}},
        {"attributes": {"OBJECTID": 2, "Type": "Recreation", "SubType": "Arena",
                        "Name": "Example Arena", "Address": "2 Arena Rd"}},
    ]
}

PARKS_PAYLOAD = {
    "features": [
        {"attributes": {"OBJECTID": 1, "ParkName": "Example Park", "Address": "3 Park Ave",
                        "Baseball": 1, "Playgrounds": 1, "Volleyball": 0}},
        {"attributes": {"OBJECTID": 2, "ParkName": "", "Address": "Nowhere"}},
    ]
}

HOMEPAGE_HTML = """
<html><head><title>Home | Exampleton</title></head><body>
<footer><p>12 Example Street, Exampleton, ON A1A 1A1 Phone: (905) 555-0100</p></footer>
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
        "cities_digest", "cities_status", "city_info", "city_news",
        "city_opendata", "city_permits", "city_recreation",
    ]
    assert all(tool.toolset == "niagara-cities" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: niagara-cities-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  cache_ttl_seconds:" in text and "default: 300" in text
    assert "  request_timeout_seconds:" in text and "default: 20" in text
    for host in ("welland.ca", "stcatharines.ca", "niagarafalls.ca", "thorold.ca",
                 "portcolborne.ca", "forterie.ca", "notl.org", "grimsby.ca",
                 "lincoln.ca", "pelham.ca", "wainfleet.ca", "westlincoln.ca",
                 "niagaraopendata.ca", "arcgisweb.welland.ca"):
        assert host in text
    assert (ROOT / "pyproject.toml").read_text(encoding="utf-8").count("eva-niagara-cities-desk") == 1
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    cli_names = sorted(
        item.name for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "niagara-cities", "niagara-cities digest", "niagara-cities info",
        "niagara-cities news", "niagara-cities opendata",
        "niagara-cities permits", "niagara-cities recreation",
        "niagara-cities status",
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


def test_supported_cities_and_allowed_hosts():
    store_mod = submodule("store")
    assert store_mod.SUPPORTED_SLUGS == [
        "welland", "st-catharines", "niagara-falls", "thorold", "port-colborne",
        "fort-erie", "niagara-on-the-lake", "grimsby", "lincoln", "pelham",
        "wainfleet", "west-lincoln",
    ]
    assert len(store_mod.CITIES) == 12
    for host in ("www.welland.ca", "welland.ca", "www.stcatharines.ca", "niagarafalls.ca",
                 "www.notl.org", "notl.org", "niagaraopendata.ca",
                 "open-welland.hub.arcgis.com", "open.niagarafalls.ca",
                 "st-catharines-open-data-2-stcatharines.hub.arcgis.com",
                 "arcgisweb.welland.ca"):
        assert host in store_mod.ALLOWED_HOSTS
    ckans = {c["slug"]: c["ckan_org"] for c in store_mod.CITIES}
    assert ckans["welland"] == "city-of-welland"
    assert ckans["st-catharines"] == "city-of-st-catharines"
    assert ckans["niagara-falls"] == "city-of-niagara-falls"
    assert ckans["fort-erie"] == "town-of-fort-erie"
    assert ckans["lincoln"] == "town-of-lincoln"
    assert ckans["niagara-on-the-lake"] == "niagara-on-the-lake"
    assert ckans["thorold"] is None and ckans["west-lincoln"] is None
    hubs = {c["slug"] for c in store_mod.CITIES if c["hub_url"]}
    assert hubs == {"welland", "st-catharines", "niagara-falls"}


def test_city_aliases_and_unknown_city():
    store_mod = submodule("store")
    cases = {
        "welland": "welland", "Welland": "welland", "city of welland": "welland",
        "welland.ca": "welland", "St. Catharines": "st-catharines",
        "st catharines": "st-catharines", "saint catharines": "st-catharines",
        "stcatharines.ca": "st-catharines", "Niagara Falls": "niagara-falls",
        "niagarafalls": "niagara-falls", "NF": "niagara-falls",
        "thorold": "thorold", "Port Colborne": "port-colborne",
        "portcolborne.ca": "port-colborne", "Fort Erie": "fort-erie",
        "forterie": "fort-erie", "NOTL": "niagara-on-the-lake",
        "niagara-on-the-lake": "niagara-on-the-lake",
        "Town of Niagara-on-the-Lake": "niagara-on-the-lake",
        "grimsby": "grimsby", "Lincoln": "lincoln", "pelham": "pelham",
        "wainfleet": "wainfleet", "West Lincoln": "west-lincoln",
        "westlincoln.ca": "west-lincoln",
    }
    for given, slug in cases.items():
        assert store_mod.resolve_city(given)["slug"] == slug, given
    with pytest.raises(store_mod.NiagaraError) as info:
        store_mod.resolve_city("atlantis")
    assert info.value.reason == "unknown_city"
    assert info.value.supported_cities == store_mod.SUPPORTED_SLUGS
    assert "welland" in str(info.value) and "west-lincoln" in str(info.value)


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
    fetch, calls = _fetcher({"welland.ca/contact-us/": CONTACT_HTML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("welland")
    assert result["ok"] is True
    assert result["city"] == "welland"
    assert result["address"] == "12 Example Street, Exampleton, ON A1A 1A1"
    assert result["phone"] == "(905) 555-0100"
    assert result["email"] == "cityhall@example.org"
    assert result["hours"] == "Monday to Friday 8:30 a.m. to 4:30 p.m."
    assert result["source_url"] == "https://www.welland.ca/contact-us/"
    assert calls[0][0] == "https://www.welland.ca/contact-us/"
    assert calls[0][1]["User-Agent"].startswith("EvaNiagaraCities/0.1")


def test_city_info_homepage_fallback_fills_missing(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({
        "welland.ca/contact-us/": BARE_HTML,
        "www.welland.ca/": CONTACT_HTML,
    })
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("city of welland")
    assert result["phone"] == "(905) 555-0100"
    assert result["address"] == "12 Example Street, Exampleton, ON A1A 1A1"
    assert len(result["source_urls"]) == 2
    assert "homepage" in result["note"]


def test_city_info_all_null_never_guessed(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"/": BARE_HTML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.info("grimsby")
    assert result["address"] is None
    assert result["phone"] is None
    assert result["email"] is None
    assert result["hours"] is None


def test_unknown_city_tool_error_details(tmp_path):
    tools_mod = submodule("tools")
    result = tools_mod.info(_services(tmp_path), tools_mod.CityInfoParams(city="atlantis"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unknown_city"
    assert "welland" in result.details["supported_cities"]


# ── news parsing ──────────────────────────────────────────────────────────────


def test_news_listing_anchors_dedupe_and_date(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"niagarafalls.ca/news/": NEWS_HTML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("niagara-falls")
    assert result["ok"] is True
    assert result["city"] == "niagara-falls"
    assert result["source_url"] == "https://niagarafalls.ca/news/"
    titles = [n["title"] for n in result["news"]]
    assert titles == ["First Story Announced For Exampleton", "Second Story Details For Exampleton"]
    first = result["news"][0]
    assert first["url"] == "https://example.org/news/posts/first-story-announced/"
    assert first["date"] == "2026-12-30"
    assert calls[0][0] == "https://niagarafalls.ca/news/"


def test_news_heading_listing(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"lincoln.ca/council-administration/news-updates": HEADING_NEWS_HTML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("Lincoln", limit=10)
    titles = [n["title"] for n in result["news"]]
    assert titles == [
        "Public Notice: Example Road Closures Starting December 7",
        "2026-27 Holiday Hours for Example Facilities",
    ]
    assert result["news"][0]["url"] == "https://www.lincoln.ca/council-administration/news-updates/story-one"
    assert result["news"][0]["date"] is None


def test_news_title_date_suffix_split(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"grimsby.ca/news/": SUFFIX_NEWS_HTML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("grimsby")
    assert result["news"][0]["title"] == "Outdoor Rink Update: Tentative Opening Date"
    assert result["news"][0]["date"] == "2026-12-30"
    assert result["news"][1]["date"] == "2026-12-18"


def test_news_rss_feed(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"welland.ca/news/": RSS_XML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("welland", limit=10)
    assert [n["title"] for n in result["news"]] == ["Feed Story One & More", "Feed Story Two"]
    assert result["news"][0]["date"] == "2026-12-29"
    assert result["news"][0]["excerpt"] == "First feed item."


def test_news_empty_listing_not_invented(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"pelham.ca/news/": BARE_HTML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("pelham")
    assert result["count"] == 0 and result["news"] == []
    assert "never invented" in result["note"]


def test_news_limit_clamped_and_invalid(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"welland.ca/news/": RSS_XML})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    assert store.news("welland", limit=999)["limit"] == 25
    with pytest.raises(store_mod.NiagaraError) as info:
        store.news("welland", limit=True)
    assert info.value.reason == "invalid_limit"


# ── recreation ────────────────────────────────────────────────────────────────


def test_recreation_welland_portal_and_facilities(tmp_path):
    store_mod = submodule("store")

    def route(url):
        if "OPENDATA_Active_Municipal_Facilities" in url:
            return FACILITIES_PAYLOAD
        if "OPENDATA_Parks" in url:
            return PARKS_PAYLOAD
        return REC_LANDING_HTML

    fetch, calls = _fetcher({
        "OPENDATA_Active_Municipal_Facilities/FeatureServer/0/query": route,
        "OPENDATA_Parks/FeatureServer/0/query": route,
        "program-registration/": route,
    })
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.recreation("welland", limit=10)
    assert result["ok"] is True
    assert result["registration_portal_url"].startswith(
        "https://anc.ca.apm.activecommunities.com/welland/home"
    )
    assert result["account_required"] is True
    assert "never" in result["account_note"]
    names = [f["name"] for f in result["facility_highlights"]]
    assert names == ["Example Central Library", "Example Arena", "Example Park"]
    park = result["facility_highlights"][2]
    assert park["amenities"] == ["Baseball", "Playgrounds"]
    # Bounded ArcGIS queries only; the portal host itself is never fetched.
    arcgis_calls = [u for u, _h in calls if "arcgisweb.welland.ca" in u]
    assert len(arcgis_calls) == 2
    assert all("resultRecordCount=20" in u and "where=1%3D1" in u for u in arcgis_calls)
    assert not any("activecommunities.com" in u for u, _h in calls)


def test_recreation_static_portal_fallback_and_empty_facilities(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})  # every fetch fails
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.recreation("thorold")
    assert result["registration_portal_url"] == (
        "https://anc.ca.apm.activecommunities.com/thoroldrec/home"
    )
    assert result["facility_highlights"] == []
    assert "recreation_landing" in result["errors"]
    assert result["partial"] is True


# ── permits + open data ───────────────────────────────────────────────────────


def test_permits_st_catharines_ckan_filter_and_service_portal(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"niagaraopendata.ca/api/3/action/package_search": CKAN_PAYLOAD})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.permits("St. Catharines")
    assert result["permit_search_url"] == (
        "https://www.stcatharines.ca/applications-licences-and-permits/building-permits/"
    )
    assert result["deep_link_only"] is True
    assert result["service_request_portal_url"] == (
        "https://www.stcatharines.ca/news-notices-and-updates/service-request-portal/"
    )
    assert [d["name"] for d in result["datasets"]] == ["building-permits-public"]
    assert result["datasets"][0]["notes_excerpt"] == "City Building Permits updated nightly."
    assert result["datasets"][0]["resources"][0]["format"] == "CSV"
    # javascript: resource dropped by the parser
    assert len(result["datasets"][0]["resources"]) == 1
    called = calls[0][0]
    assert "organization%3Acity-of-st-catharines" in called
    assert "permits" in _q(called)["q"][0]


def test_permits_welland_arcgis_dataset_and_no_org_city(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({"package_search": CKAN_PAYLOAD})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    welland = store.permits("welland")
    assert welland["datasets"][-1]["source"] == "arcgis"
    assert "OPENDATA_Building_Permits_Pre_May_2019" in welland["datasets"][-1]["url"]
    assert welland["service_request_portal_url"] is None
    thorold = store.permits("thorold")
    assert thorold["ckan_org"] is None
    assert thorold["datasets"] == []
    assert "no Niagara Open Data CKAN organization" in thorold["note"]


def test_opendata_niagara_falls_ckan_and_hub(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({
        "open.niagarafalls.ca/api/search": HUB_PAYLOAD,
        "niagaraopendata.ca/api/3/action/package_search": CKAN_PAYLOAD,
    })
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("niagara-falls", query="libraries", limit=5)
    assert result["ckan"]["organization"] == "city-of-niagara-falls"
    assert result["ckan"]["count"] == 15
    assert result["dataset_count"] == 3
    assert result["hub_count"] == 2
    assert result["arcgis_hub"]["items"][0]["title"] == "Example Libraries"
    assert result["arcgis_hub"]["items"][1]["url"].startswith(
        "https://open.niagarafalls.ca/datasets/def456_0"
    )
    called_urls = " ".join(u for u, _h in calls)
    assert "organization%3Acity-of-niagara-falls" in called_urls
    assert "q=libraries" in called_urls


def test_opendata_no_sources_city_is_explicit_empty(tmp_path):
    store_mod = submodule("store")

    def fetch(url, headers):
        raise AssertionError("no configured source must not be fetched")

    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.opendata("west-lincoln", query="anything")
    assert result["ok"] is True
    assert result["ckan"]["configured"] is False
    assert result["arcgis_hub"]["configured"] is False
    assert result["dataset_count"] == 0 and result["hub_count"] == 0
    assert "no Niagara Open Data CKAN organization" in result["note"]


def test_opendata_all_sources_fail_raises(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.NiagaraError) as info:
        store.opendata("welland")
    assert info.value.reason == "network"
    assert "facilities" not in str(info.value)  # facilities are the recreation tool's surface


# ── cache / refusal / http errors ─────────────────────────────────────────────


def test_cache_hit_then_stale_on_refresh_failure(tmp_path):
    store_mod = submodule("store")
    state = {"now": NOW, "fail": False, "calls": 0}

    def fetch(url, headers):
        state["calls"] += 1
        if state["fail"]:
            raise RuntimeError("boom")
        return RSS_XML

    store = store_mod.NiagaraCitiesStore(
        _services(tmp_path), fetcher=fetch, clock=lambda: state["now"]
    )
    first = store.news("welland")
    assert first["cached"] is False and first["count"] == 2
    second = store.news("welland")
    assert second["cached"] is True and second["stale"] is False
    assert state["calls"] == 1
    state["now"] = NOW + 301
    state["fail"] = True
    stale = store.news("welland")
    assert stale["stale"] is True and stale["cached"] is True
    assert "cache_error" in stale


def test_cache_disabled_refetches(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"welland.ca/news/": RSS_XML})
    store = store_mod.NiagaraCitiesStore(
        _services(tmp_path, cache_ttl_seconds=0), fetcher=fetch, clock=lambda: NOW
    )
    store.news("welland")
    store.news("welland")
    assert len([u for u, _h in calls if "welland.ca/news/" in u]) == 2


def test_allowed_hosts_refusal():
    store_mod = submodule("store")
    store = store_mod.NiagaraCitiesStore(None, fetcher=lambda url, headers: (_ for _ in ()).throw(AssertionError("must not fetch")))
    for url in ("https://evil.example.org/x", "http://www.welland.ca/x",
                "https://anc.ca.apm.activecommunities.com/welland/home"):
        with pytest.raises(store_mod.NiagaraError) as info:
            store._fetch_bytes("test", url, accept="text/html")
        assert info.value.reason == "refused", url


def test_http_status_mapping_via_fake_services(tmp_path):
    store_mod = submodule("store")
    fake = FakeHttp([("welland.ca/news/", (429, "slow down"))])
    store = store_mod.NiagaraCitiesStore(_services(tmp_path, fake), clock=lambda: NOW)
    with pytest.raises(store_mod.NiagaraError) as info:
        store.news("welland")
    assert info.value.reason == "rate_limited"

    fake404 = FakeHttp([("welland.ca/news/", (404, "nope"))])
    store404 = store_mod.NiagaraCitiesStore(_services(tmp_path, fake404), clock=lambda: NOW)
    with pytest.raises(store_mod.NiagaraError) as info404:
        store404.news("welland")
    assert info404.value.reason == "not_found"


# ── digest + status ───────────────────────────────────────────────────────────


def test_digest_partial_failure_labelled(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({
        "welland.ca/news/": RSS_XML,
        "stcatharines.ca/news/": NEWS_HTML,
    })
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.digest(limit_per_city=2)
    assert result["ok"] is True
    assert result["partial"] is True
    assert result["cities_ok"] == 2
    assert result["total_items"] == 4
    by_slug = {s["city"]: s for s in result["cities"]}
    assert by_slug["welland"]["count"] == 2
    assert by_slug["thorold"]["ok"] is False
    assert by_slug["thorold"]["error"]
    assert set(result["errors"]) == set(store_mod.SUPPORTED_SLUGS) - {"welland", "st-catharines"}


def test_digest_all_fail_raises(tmp_path):
    store_mod = submodule("store")
    fetch, _calls = _fetcher({})
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.NiagaraError) as info:
        store.digest()
    assert info.value.reason == "network"


def test_status_matrix_with_one_failure(tmp_path):
    store_mod = submodule("store")
    routes = {"niagaraopendata.ca/api/3/action/package_search": CKAN_PAYLOAD}
    for city in store_mod.CITIES:
        if city["slug"] == "wainfleet":
            continue
        routes[city["domain"] + "/"] = HOMEPAGE_HTML
    fetch, _calls = _fetcher(routes)
    store = store_mod.NiagaraCitiesStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.status()
    assert result["ok"] is True
    assert result["summary"]["total"] == 12
    assert result["summary"]["reachable"] == 11
    assert result["summary"]["unreachable"] == 1
    assert result["summary"]["with_ckan_org"] == 6
    assert result["summary"]["with_arcgis_hub"] == 3
    by_slug = {r["slug"]: r for r in result["cities"]}
    assert by_slug["wainfleet"]["reachable"] is False
    assert by_slug["wainfleet"]["error"]
    assert by_slug["welland"]["phone_found"] is True
    assert by_slug["welland"]["ckan_dataset_count"] == 15
    assert by_slug["thorold"]["ckan_dataset_count"] is None
    assert result["settings"] == {"cache_ttl_seconds": 300, "request_timeout_seconds": 20}


# ── tool handlers + params ────────────────────────────────────────────────────


def test_tool_handlers_toolerror_and_params(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def limited(self, *args, **kwargs):
        raise store_mod.NiagaraError("Niagara Falls news: rate limited (HTTP 429).", reason="rate_limited")

    monkeypatch.setattr(store_mod.NiagaraCitiesStore, "news", limited)
    result = tools_mod.news(services, tools_mod.CityNewsParams(city="niagara-falls"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for method_name, handler, call in (
        ("status", tools_mod.status, (services,)),
        ("info", tools_mod.info, (services, tools_mod.CityInfoParams(city="welland"))),
        ("recreation", tools_mod.recreation, (services, tools_mod.RecreationParams(city="welland"))),
        ("permits", tools_mod.permits, (services, tools_mod.CityPermitsParams(city="welland"))),
        ("opendata", tools_mod.opendata, (services, tools_mod.OpenDataParams(city="welland"))),
        ("digest", tools_mod.digest, (services, tools_mod.DigestParams())),
    ):
        monkeypatch.setattr(store_mod.NiagaraCitiesStore, method_name, kaboom)
        out = handler(*call)
        assert isinstance(out, ToolError) and out.details["reason"] == "error", method_name

    from pydantic import ValidationError

    assert tools_mod.CityNewsParams(city="welland").limit == 5
    assert tools_mod.RecreationParams(city="welland").limit == 10
    assert tools_mod.OpenDataParams(city="welland").query == ""
    assert tools_mod.DigestParams().limit_per_city == 3
    with pytest.raises(ValidationError):
        tools_mod.CityNewsParams(city="welland", limit=0)
    with pytest.raises(ValidationError):
        tools_mod.CityNewsParams(city="welland", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.RecreationParams(city="welland", limit=21)
    with pytest.raises(ValidationError):
        tools_mod.OpenDataParams(city="welland", query="x" * 301)
    with pytest.raises(ValidationError):
        tools_mod.CityInfoParams(city="")
    with pytest.raises(ValidationError):
        tools_mod.DigestParams(limit_per_city=11)


# ── CLI ───────────────────────────────────────────────────────────────────────


def _all_routes():
    def arcgis(url):
        if "OPENDATA_Active_Municipal_Facilities" in url:
            return 200, FACILITIES_PAYLOAD
        return 200, PARKS_PAYLOAD

    routes = [
        ("niagaraopendata.ca/api/3/action/package_search", (200, CKAN_PAYLOAD)),
        ("open.niagarafalls.ca/api/search", (200, HUB_PAYLOAD)),
        ("st-catharines-open-data-2-stcatharines.hub.arcgis.com/api/search", (200, HUB_PAYLOAD)),
        ("open-welland.hub.arcgis.com/api/search", (200, HUB_PAYLOAD)),
        ("arcgisweb.welland.ca", arcgis),
        ("welland.ca/contact-us/", (200, CONTACT_HTML)),
        ("welland.ca/community-and-recreation/", (200, REC_LANDING_HTML)),
        ("welland.ca/news/", (200, RSS_XML)),
        ("stcatharines.ca/news/", (200, NEWS_HTML)),

        ("niagarafalls.ca/news/", (200, NEWS_HTML)),
        ("thorold.ca/news", (200, NEWS_HTML)),
        ("portcolborne.ca/government-news/news-notices", (200, NEWS_HTML)),
        ("forterie.ca/news", (200, NEWS_HTML)),
        ("notl.org/news", (200, NEWS_HTML)),
        ("grimsby.ca/news/", (200, NEWS_HTML)),
        ("lincoln.ca/council-administration/news-updates", (200, HEADING_NEWS_HTML)),
        ("pelham.ca/news/", (200, NEWS_HTML)),
        ("wainfleet.ca/news", (200, NEWS_HTML)),
        ("westlincoln.ca/news/", (200, NEWS_HTML)),
    ]
    store_mod = submodule("store")
    for city in store_mod.CITIES:
        routes.append((city["domain"] + "/", (200, HOMEPAGE_HTML)))
    return routes


def test_cli_commands_and_json_everywhere(tmp_path):
    module = load_package()
    services = _services(tmp_path, FakeHttp(_all_routes()))
    ctx = CliContext(plugin_id="niagara-cities-desk", services=services)

    root = _cli_handler(module, "niagara-cities")(ctx, {})
    assert root.status == 0
    for name in ("status", "info", "news", "recreation", "permits", "opendata", "digest"):
        assert f"niagara-cities {name}" in root.text
    assert "welland" in root.text and "west-lincoln" in root.text

    checks = {
        "niagara-cities status": ({}, "Niagara Cities:", ["cities", "summary"]),
        "niagara-cities info": ({"city": "welland"}, "City of Welland", ["address", "phone", "hours"]),
        "niagara-cities news": ({"city": "welland", "limit": 2}, "City of Welland news: 2", ["news"]),
        "niagara-cities recreation": ({"city": "welland"}, "facility highlights: 3", ["facility_highlights", "registration_portal_url"]),
        "niagara-cities permits": ({"city": "st-catharines"}, "open permit datasets: 1", ["datasets", "permit_search_url"]),
        "niagara-cities opendata": ({"city": "niagara-falls", "limit": 5}, "open data", ["ckan", "arcgis_hub"]),
        "niagara-cities digest": ({"limit_per_city": 1}, "cities digest", ["cities", "total_items"]),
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

    info_cmd = _cli_handler(module, "niagara-cities info")
    assert "555-0100" in info_cmd(ctx, {"city": "Welland"}).text  # parsed live from fixture
    missing = info_cmd(ctx, {})
    assert missing.status == 1 and "welland" in missing.text
    unknown = info_cmd(ctx, {"city": "atlantis"})
    assert unknown.status == 1 and "Unknown city" in unknown.text

    news_cmd = _cli_handler(module, "niagara-cities news")
    bad_limit = news_cmd(ctx, {"city": "welland", "limit": 999})
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗")

    digest_cmd = _cli_handler(module, "niagara-cities digest")
    bad_digest_limit = digest_cmd(ctx, {"limit_per_city": 99})
    assert bad_digest_limit.status == 1 and bad_digest_limit.text.startswith("✗")


def test_cli_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path, FakeHttp(_all_routes()))
    ctx = CliContext(plugin_id="niagara-cities-desk", services=services)

    def boom(self, *args, **kwargs):
        raise store_mod.NiagaraError("Niagara Falls news: network error.", reason="network")

    monkeypatch.setattr(store_mod.NiagaraCitiesStore, "news", boom)
    failed = _cli_handler(module, "niagara-cities news")(ctx, {"city": "niagara-falls"})
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "network" in failed.text
