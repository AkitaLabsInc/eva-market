"""IPSC Desk: manifest, status, parsers, HTTP transport, tools and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error
from datetime import UTC, datetime

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from ipsc_desk_fixtures import (
    CALENDAR_CHANGED_HTML,
    CALENDAR_EMPTY_HTML,
    CALENDAR_PAGE1_HTML,
    CALENDAR_PAGE2_HTML,
    LEGACY_RESULTS_2026_HTML,
    LEGACY_RESULTS_2027_EMPTY_HTML,
    LEGACY_RESULTS_CHANGED_HTML,
    NOW,
    WP_PAGES_JSON,
    WP_POSTS_JSON,
    FakeResponse,
    _fetcher,
    _services,
)
from ipsc_desk_test_support import ROOT, load_package, submodule


def _store(tmp_path, routes, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.IpscDeskStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW
    )
    return store, calls


def _all_routes():
    return [
        ("/wp-json/wp/v2/posts", WP_POSTS_JSON),
        ("/wp-json/wp/v2/pages", WP_PAGES_JSON),
        ("indexnew.php?year=2027", LEGACY_RESULTS_2027_EMPTY_HTML),
        ("indexnew.php?year=2026", LEGACY_RESULTS_2026_HTML),
        ("ipsc-calendar.com/matches?country=CA&page=2", CALENDAR_PAGE2_HTML),
        ("ipsc-calendar.com/matches", CALENDAR_PAGE1_HTML),
    ]


def test_manifest_tools_cli_and_files():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "ipsc_calendar",
        "ipsc_news",
        "ipsc_page",
        "ipsc_results",
        "ipsc_status",
    ]
    assert module.TOOLSET == "ipsc-desk"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: ipsc-desk" in text
    assert "label: IPSC Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "legacy.ipscadmin.org" in text
    assert "PractiScore" in text and "scoring.services" in text
    assert "not an official federation API" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "ipsc",
        "ipsc calendar",
        "ipsc news",
        "ipsc pages",
        "ipsc results",
        "ipsc status",
    ]
    for filename in (
        "README.md",
        "LICENSE",
        ".gitignore",
        "plugin.yaml",
        "__init__.py",
        "store.py",
        "tools.py",
        "cli.py",
    ):
        assert (ROOT / filename).is_file()
    assert (ROOT / "tests" / "conftest.py").is_file()
    assert (ROOT / "tests" / "ipsc_desk_test_support.py").is_file()


def test_status_sources_caveats_and_limits(tmp_path):
    store_mod = submodule("store")
    result = store_mod.IpscDeskStore(_services(tmp_path)).status()

    assert result["ok"] is True
    assert result["plugin"] == "ipsc-desk"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "ipsc-desk"
    assert result["verified_on"] == "2027-01-02"
    assert result["keyless"] is True
    sources = result["sources"]
    assert sources["wordpress_rest_api"]["verified"] is True
    assert sources["official_match_results"]["verified"] is True
    assert sources["official_match_results"]["legacy_url"] == "https://legacy.ipscadmin.org/results/indexnew.php"
    assert sources["ipsc_calendar"]["verified"] is True
    assert sources["ipsc_calendar"]["independent"] is True
    assert sources["scoring_services"]["used"] is False
    assert "not an official IPSC" in sources["scoring_services"]["note"]
    assert sources["practiscore"]["used"] is False
    assert "no documented public API" in sources["practiscore"]["note"]
    assert result["availability"]["official_federation_events_api"] is False
    assert result["availability"]["practiscore_api"] is False
    limits = result["limits"]
    assert limits["news_limit_max"] == 15
    assert limits["page_limit_max"] == 10
    assert limits["results_limit_max"] == 15
    assert limits["calendar_limit_max"] == 25
    caveats = " ".join(result["caveats"])
    assert "match organizers" in caveats
    assert "no documented public API" in caveats
    assert "independent aggregator" in caveats
    assert "rulebook" in caveats.lower() or "Rulebooks" in caveats
    for url in result["endpoints"]["robots"].values():
        assert url.startswith("https://")


def test_news_normalization_limits_and_errors(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(tmp_path, [("/wp-json/wp/v2/posts", WP_POSTS_JSON)])
    result = store.news(limit=5)
    assert result["ok"] is True
    assert result["limit"] == 5
    assert result["returned_by_api"] == 4
    assert result["skipped"] == 2
    assert result["count"] == 2
    first, second = result["results"]
    assert first == {
        "id": 6747,
        "title": "2027 IPSC Anti-Doping Rules Published",
        "date": "2027-01-01T13:00:28Z",
        "excerpt_short": "IPSC Anti-Doping Rules (January 1, 2027 Version) are now available for distribution […]",
        "url": "https://www.ipsc.org/2027-ipsc-anti-doping-rules-published/",
    }
    assert second["id"] == 6697
    assert second["title"] == "The IPSC Store BLACK FRIDAY has been officially begun!"
    assert second["excerpt_short"] == "The IPSCStore BLACK FRIDAY’s deals."
    assert second["date"] == "2026-11-25T15:07:59Z"
    url = calls[0]["url"]
    assert url.startswith("https://ipsc.org/wp-json/wp/v2/posts?")
    assert "per_page=5" in url
    assert "_fields=id%2Cdate_gmt%2Cdate%2Clink%2Ctitle%2Cexcerpt" in url
    assert "orderby=date" in url and "order=desc" in url
    assert "EvaIpscDesk/" in calls[0]["headers"]["User-Agent"]
    assert calls[0]["headers"]["Accept"] == "application/json"

    for bad in (0, 16, -1, True, "abc", 1.5):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.news(limit=bad)
        assert excinfo.value.reason == "invalid_arguments"

    # Unexpected top-level JSON shape.
    store2, _ = _store(tmp_path, [("/wp-json/wp/v2/posts", '{"code": "rest_error"}')])
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store2.news(limit=1)
    assert excinfo.value.reason == "bad_upstream_response"

    # Invalid JSON text.
    store3, _ = _store(tmp_path, [("/wp-json/wp/v2/posts", "not json")])
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store3.news(limit=1)
    assert excinfo.value.reason == "bad_upstream_response"


def test_page_search_normalization_and_validation(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(tmp_path, [("/wp-json/wp/v2/pages", WP_PAGES_JSON)])
    result = store.page(query="rules", limit=2)
    assert result["ok"] is True
    assert result["query"] == "rules"
    assert result["returned_by_api"] == 3
    assert result["skipped"] == 1
    assert result["count"] == 2
    assert result["results"][0] == {
        "title": "Rules FAQs",
        "url": "https://www.ipsc.org/ipsc-rules/rules-faqs/",
        "excerpt_short": "RULES FAQs Handgun Divisions Open Division … See Appendix D1 in the IPSC Handgun Rulebook.",
    }
    assert result["results"][1]["title"] == "S&O: Handgun"
    url = calls[0]["url"]
    assert url.startswith("https://ipsc.org/wp-json/wp/v2/pages?")
    assert "search=rules" in url and "per_page=2" in url

    for bad in (None, "", "   ", "x" * 101, "bad\x00query"):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.page(query=bad, limit=2)
        assert excinfo.value.reason == "invalid_arguments"
    for bad in (0, 11, True, "abc"):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.page(query="rules", limit=bad)
        assert excinfo.value.reason == "invalid_arguments"
    store2, _ = _store(tmp_path, [("/wp-json/wp/v2/pages", '{"code": "rest_error"}')])
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store2.page(query="rules", limit=1)
    assert excinfo.value.reason == "bad_upstream_response"


def test_results_parsing_fallback_and_validation(tmp_path):
    store_mod = submodule("store")
    routes = [
        ("indexnew.php?year=2027", LEGACY_RESULTS_2027_EMPTY_HTML),
        ("indexnew.php?year=2026", LEGACY_RESULTS_2026_HTML),
    ]
    store, calls = _store(tmp_path, routes)
    # Clock is 2027: current year is empty, so the tool falls back to 2026 with a note.
    result = store.results(limit=5)
    assert result["ok"] is True
    assert result["requested_year"] == 2027
    assert result["year"] == 2026
    assert result["fallback"] is True
    assert result["count"] == 2 and result["total_rows"] == 2
    assert result["available_years"] == [2027, 2026, 2025]
    assert result["results"] == [
        {
            "title": "6°christmas Match, Italy",
            "url": "https://legacy.ipscadmin.org/results/matchResult.php?ref=E01313725",
            "date": "2026-12-19",
            "level": "III",
        },
        {
            "title": "Ulmer Münster Cup, Germany",
            "url": "https://legacy.ipscadmin.org/results/matchResult.php?ref=E81211840",
            "date": "2026-12-18",
            "level": "III",
        },
    ]
    assert "No results have been posted yet for 2027" in " ".join(result["notes"])
    assert [c["url"] for c in calls] == [
        "https://legacy.ipscadmin.org/results/indexnew.php?year=2027",
        "https://legacy.ipscadmin.org/results/indexnew.php?year=2026",
    ]

    # Explicit year: no fallback, and an empty year returns an honest empty list.
    store2, calls2 = _store(tmp_path, routes)
    empty = store2.results(year=2027, limit=5)
    assert empty["requested_year"] == 2027 and empty["year"] == 2027
    assert empty["fallback"] is False and empty["count"] == 0
    assert empty["results"] == [] and empty["total_rows"] == 0
    assert "No results have been posted yet for 2027" in empty["note"]
    assert len(calls2) == 1

    store3, _ = _store(tmp_path, routes)
    explicit = store3.results(year=2026, limit=1)
    assert explicit["requested_year"] == 2026 and explicit["year"] == 2026
    assert explicit["fallback"] is False
    assert explicit["count"] == 1 and explicit["total_rows"] == 2

    # When the current year itself has results, no fallback note appears.
    store4, calls4 = _store(
        tmp_path, [("indexnew.php?year=2026", LEGACY_RESULTS_2026_HTML)]
    )
    store4._clock = lambda: datetime(2026, 6, 1, tzinfo=UTC).timestamp()
    current = store4.results(limit=3)
    assert current["requested_year"] == 2026 and current["year"] == 2026
    assert current["fallback"] is False and current["count"] == 2

    # Validation.
    for bad in (2002, 2029, True, "abc", 2026.5):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.results(year=bad, limit=2)
        assert excinfo.value.reason == "invalid_arguments"
    for bad in (0, 16, True, "abc"):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.results(year=2026, limit=bad)
        assert excinfo.value.reason == "invalid_arguments"

    # A page that is neither results nor a "no results" notice is a structure change.
    store5, _ = _store(
        tmp_path, [("indexnew.php?year=2026", LEGACY_RESULTS_CHANGED_HTML)]
    )
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store5.results(year=2026, limit=5)
    assert excinfo.value.reason == "bad_upstream_response"


def test_calendar_parsing_filters_pagination_and_validation(tmp_path):
    store_mod = submodule("store")
    routes = [
        ("country=CA&page=2", CALENDAR_PAGE2_HTML),
        ("country=CA", CALENDAR_PAGE1_HTML),
        ("country=US&q=shotgun", CALENDAR_PAGE1_HTML),
        ("country=all&q=zzzz", CALENDAR_EMPTY_HTML),
        ("country=all", CALENDAR_PAGE1_HTML),
    ]
    store, calls = _store(tmp_path, routes)
    result = store.calendar(country="ca", limit=2)
    assert result["ok"] is True
    assert result["country"] == "CA"
    assert result["count"] == 2 and result["total_matches"] == 30
    assert result["pages_fetched"] == 1
    first, second = result["results"]
    assert first == {
        "name": "Smedjans GK JAN",
        "date": "2027-01-03",
        "date_text": "3 Jan",
        "location": "Eskilstuna, Sweden",
        "url": "https://ipsc-calendar.com/match/smedjans-gk-jan-2027",
        "level": "Level I",
        "disciplines": ["Handgun"],
        "status": "Registration open",
        "deadline": "Registration closes tomorrow",
        "meta": "min 28 rds",
        "country_code": "SE",
    }
    assert second["name"] == "The Prospectors Payday"
    assert second["date"] == "2027-06-05..2027-06-06"
    assert second["date_text"] == "5–6 Jun"
    assert second["disciplines"] == ["PCC", "Handgun"]
    assert second["status"] is None and second["deadline"] is None
    assert second["country_code"] == "CA"
    assert calls[0]["url"].startswith("https://ipsc-calendar.com/matches?")
    assert "country=CA" in calls[0]["url"]

    # Pagination: limit 4 needs page 2 (range + cross-year dates).
    store2, calls2 = _store(tmp_path, routes)
    paged = store2.calendar(country="CA", limit=4)
    assert paged["count"] == 4 and paged["pages_fetched"] == 2
    assert len(calls2) == 2 and "page=2" in calls2[1]["url"]
    third, fourth = paged["results"][2], paged["results"][3]
    assert third["url"] == "https://ipsc-calendar.com/match/midwestern-shotgun-2027"
    assert third["date"] == "2027-07-29..2027-08-01"
    assert third["date_text"] == "29 Jul – 1 Aug"
    assert fourth["name"] == "NTSA TBT Shorts Winter Postal League"
    assert fourth["date"] == "2027-10-01..2028-02-28"
    assert fourth["date_text"] == "1 Oct – 28 Feb"
    assert fourth["status"] == "Registration closed"

    # Default country is 'all' (avoids the site's IP-based country guess) and query is sent.
    store3, calls3 = _store(tmp_path, routes)
    all_result = store3.calendar(limit=1)
    assert "country=all" in calls3[0]["url"]
    store4, calls4 = _store(tmp_path, routes)
    store4.calendar(country="US", query="shotgun", limit=1)
    assert "country=US" in calls4[0]["url"] and "q=shotgun" in calls4[0]["url"]

    # Honest empty result (not an error).
    store5, _ = _store(tmp_path, routes)
    empty = store5.calendar(query="zzzz", limit=5)
    assert empty["ok"] is True and empty["count"] == 0
    assert empty["total_matches"] == 0 and empty["results"] == []
    assert "No matches matched" in " ".join(empty["notes"])

    # Validation.
    for bad in ("Canada", "C1", "CAN", "x" * 20, "a\x00b"):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.calendar(country=bad, limit=2)
        assert excinfo.value.reason == "invalid_arguments"
    assert store.calendar(country="  ", limit=1)["country"] == "all"
    for bad in (0, 26, True, "abc"):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.calendar(country="CA", limit=bad)
        assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store.calendar(query="x" * 101, limit=1)
    assert excinfo.value.reason == "invalid_arguments"
    # Blank optional query is ignored.
    store6, calls6 = _store(tmp_path, routes)
    assert store6.calendar(query="   ", limit=1).get("query") is None
    assert "q=" not in calls6[0]["url"]

    # A redesigned page with neither cards nor a "No matches found" notice errors.
    store7, _ = _store(
        tmp_path, [("country=CA", CALENDAR_CHANGED_HTML)]
    )
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store7.calendar(country="CA", limit=5)
    assert excinfo.value.reason == "bad_upstream_response"


def test_http_transport_with_monkeypatched_urlopen(tmp_path, monkeypatch):
    store_mod = submodule("store")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append(
            {
                "url": request.full_url,
                "timeout": timeout,
                "headers": dict(request.header_items()),
            }
        )
        if "/wp-json/wp/v2/posts" in request.full_url:
            return FakeResponse(WP_POSTS_JSON.encode("utf-8"))
        return FakeResponse(b"<html></html>")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.IpscDeskStore(_services(tmp_path, request_timeout_seconds=7), clock=lambda: NOW)
    assert store.news(limit=2)["count"] == 2
    assert seen[0]["url"].startswith("https://ipsc.org/wp-json/wp/v2/posts?")
    assert seen[0]["timeout"] == 7.0
    assert seen[0]["headers"]["User-agent"].startswith("EvaIpscDesk/0.1")

    for code, expected in ((404, "HTTP 404"), (429, "HTTP 429"), (403, "HTTP 403"), (503, "HTTP 503")):
        def failing(request, timeout=None, code=code):
            raise urllib.error.HTTPError(request.full_url, code, "err", {}, None)

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", failing)
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store.news(limit=1)
        assert excinfo.value.reason == "http"
        assert excinfo.value.status == code
        assert expected in str(excinfo.value)

    def network_error(request, timeout=None):
        raise urllib.error.URLError("boom")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", network_error)
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store.news(limit=1)
    assert excinfo.value.reason == "network"

    def timeout_error(request, timeout=None):
        raise TimeoutError("slow")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", timeout_error)
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store.news(limit=1)
    assert excinfo.value.reason == "network"

    # Oversized body.
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store.news(limit=1)
    assert excinfo.value.reason == "too_large"


def test_fetch_refuses_unexpected_urls_and_bad_fetchers(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(tmp_path, [])
    for url in (
        "https://evil.example/wp-json/wp/v2/posts?per_page=1",
        "http://ipsc.org/wp-json/wp/v2/posts?per_page=1",
        "https://ipsc.org/wp-admin/admin-ajax.php",
        "https://ipsc.org/wp-json/wp/v2/users?per_page=1",
        "https://legacy.ipscadmin.org/results/indexnew.php",
        "https://legacy.ipscadmin.org/results/other.php?year=2026",
        "https://ipsc-calendar.com/admin",
        "https://ipsc-calendar.com/matches/../admin",
        "https://evil.example/matches",
    ):
        with pytest.raises(store_mod.IpscDeskError) as excinfo:
            store._fetch_text("test", url, accept="text/html")
        assert excinfo.value.reason == "invalid_arguments", url
    assert calls == []

    store2 = store_mod.IpscDeskStore(
        _services(tmp_path),
        fetcher=lambda url, headers: (_ for _ in ()).throw(ValueError("x")),
        clock=lambda: NOW,
    )
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store2.news(limit=1)
    assert excinfo.value.reason == "network"
    store3 = store_mod.IpscDeskStore(
        _services(tmp_path), fetcher=lambda url, headers: 123, clock=lambda: NOW
    )
    with pytest.raises(store_mod.IpscDeskError) as excinfo:
        store3.news(limit=1)
    assert excinfo.value.reason == "bad_upstream_response"


def test_tool_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    assert isinstance(tools_mod.page(services, tools_mod.PageParams(query="   ")), ToolError)
    bad_cal = tools_mod.calendar(services, tools_mod.CalendarParams(country="Canada", limit=3))
    assert isinstance(bad_cal, ToolError)
    assert bad_cal.details["reason"] == "invalid_arguments"
    bad_year = tools_mod.results(services, tools_mod.ResultsParams(year=1999, limit=3))
    assert isinstance(bad_year, ToolError)
    assert bad_year.details["reason"] == "invalid_arguments"

    def boom(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", boom)
    for call, args in (
        (tools_mod.news, tools_mod.NewsParams(limit=3)),
        (tools_mod.page, tools_mod.PageParams(query="rules", limit=3)),
        (tools_mod.results, tools_mod.ResultsParams(limit=3)),
        (tools_mod.calendar, tools_mod.CalendarParams(country="CA", limit=3)),
    ):
        result = call(services, args)
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "network"
    status = tools_mod.status(services)
    assert isinstance(status, dict) and status["plugin"] == "ipsc-desk"

    def explode(*args, **kwargs):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(store_mod.IpscDeskStore, "calendar", explode)
    unexpected = tools_mod.calendar(services, tools_mod.CalendarParams(limit=1))
    assert isinstance(unexpected, ToolError)
    assert unexpected.details["reason"] == "error"
    assert "secret internals" not in unexpected.message


def test_helpers():
    store_mod = submodule("store")
    assert store_mod._html_to_text("<p>Hello&nbsp;<b>World</b> &amp; more</p>") == "Hello World & more"
    assert store_mod._html_to_text(None) is None
    assert store_mod._short_text("a" * 300, 20).endswith("…")
    assert len(store_mod._short_text("a" * 300, 20)) <= 21
    assert store_mod._legacy_result_url("matchResult.php?ref=E01313725") == (
        "https://legacy.ipscadmin.org/results/matchResult.php?ref=E01313725"
    )
    assert store_mod._legacy_result_url("/results/matchResult.php?ref=ABC123") == (
        "https://legacy.ipscadmin.org/results/matchResult.php?ref=ABC123"
    )
    assert store_mod._legacy_result_url("https://legacy.ipscadmin.org/results/matchResult.php?ref=ABC123")
    assert store_mod._legacy_result_url("https://evil.example/results/matchResult.php?ref=ABC123") is None
    assert store_mod._legacy_result_url("matchResult.php?ref=bad ref!") is None
    assert store_mod._legacy_result_url("other.php?ref=ABC123") is None
    assert store_mod._calendar_slug("/match/smedjans-gk-jan-2027") == "smedjans-gk-jan-2027"
    assert store_mod._calendar_slug("https://ipsc-calendar.com/match/abc-2027") == "abc-2027"
    assert store_mod._calendar_slug("https://evil.example/match/abc-2027") is None
    assert store_mod._calendar_slug("/match/../../etc") is None
    assert store_mod._page_from_href("?country=CA&page=2") == 2
    assert store_mod._page_from_href("?page=0") is None
    assert store_mod._page_from_href("/matches") is None
    assert store_mod._year_from_calendar_title("IPSC Matches 2027 — Upcoming Schedule | IPSC Calendar") == 2027
    assert store_mod._year_from_calendar_title(
        "Search: shotgun — IPSC Matches in United States 2027 | IPSC Calendar"
    ) == 2027
    assert store_mod._year_from_calendar_title("Search: IPSC Matches 2024 — IPSC Matches 2027 | IPSC Calendar") == 2027
    assert store_mod._year_from_calendar_title("no year here") is None
    parsed = store_mod.normalize_post(
        {
            "id": 5,
            "date": "2027-01-01T08:00:28",
            "link": "https://www.ipsc.org/x/",
            "title": {"rendered": "T"},
            "excerpt": {"rendered": "<p>E</p>"},
        }
    )
    assert parsed["date"] == "2027-01-01T08:00:28Z"


def test_testhost_tools_and_cli_end_to_end(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "/wp-json/wp/v2/posts" in url:
            return FakeResponse(WP_POSTS_JSON.encode("utf-8"))
        if "/wp-json/wp/v2/pages" in url:
            return FakeResponse(WP_PAGES_JSON.encode("utf-8"))
        if "legacy.ipscadmin.org/results/indexnew.php" in url:
            if "year=2027" in url:
                return FakeResponse(LEGACY_RESULTS_2027_EMPTY_HTML.encode("utf-8"))
            if "year=2026" in url:
                return FakeResponse(LEGACY_RESULTS_2026_HTML.encode("utf-8"))
        if "ipsc-calendar.com/matches" in url:
            if "q=zzzz" in url:
                return FakeResponse(CALENDAR_EMPTY_HTML.encode("utf-8"))
            if "page=2" in url:
                return FakeResponse(CALENDAR_PAGE2_HTML.encode("utf-8"))
            return FakeResponse(CALENDAR_PAGE1_HTML.encode("utf-8"))
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    fake_services = FakeServices(
        profile_home=tmp_path, settings={"request_timeout_seconds": 9}
    )
    with TestHost(module.plugin, services=fake_services, plugin_id="ipsc-desk") as host:
        status = host.call_tool("ipsc_status", {})
        assert status["plugin"] == "ipsc-desk"
        assert status["verified_on"] == "2027-01-02"

        news = host.call_tool("ipsc_news", {"limit": 5})
        assert news["count"] == 2
        assert news["results"][0]["title"] == "2027 IPSC Anti-Doping Rules Published"

        pages = host.call_tool("ipsc_page", {"query": "rules", "limit": 2})
        assert pages["count"] == 2
        assert pages["results"][0]["title"] == "Rules FAQs"

        results = host.call_tool("ipsc_results", {"limit": 3})
        assert results["requested_year"] == 2027 and results["year"] == 2026
        assert results["fallback"] is True and results["count"] == 2

        calendar = host.call_tool("ipsc_calendar", {"country": "CA", "limit": 2})
        assert calendar["count"] == 2 and calendar["total_matches"] == 30

        # ToolParams schema rejections (strict, extra=forbid).
        for tool_name, payload in (
            ("ipsc_news", {"limit": 0}),
            ("ipsc_news", {"limit": 16}),
            ("ipsc_news", {"extra": 1}),
            ("ipsc_page", {"query": ""}),
            ("ipsc_page", {"query": "rules", "limit": 11}),
            ("ipsc_page", {"limit": 3}),
            ("ipsc_results", {"limit": 16}),
            ("ipsc_results", {"year": "abc"}),
            ("ipsc_calendar", {"limit": 26}),
            ("ipsc_calendar", {"country": "X" * 17}),
            ("ipsc_calendar", {"query": "x" * 101}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, payload)

        # Handler-level validation returns ToolError (never raises).
        whitespace = host.call_tool("ipsc_page", {"query": "   "})
        assert isinstance(whitespace, ToolError)
        assert whitespace.details["reason"] == "invalid_arguments"
        bad_country = host.call_tool("ipsc_calendar", {"country": "Canada"})
        assert isinstance(bad_country, ToolError)
        assert bad_country.details["reason"] == "invalid_arguments"
        bad_year = host.call_tool("ipsc_results", {"year": 1999})
        assert isinstance(bad_year, ToolError)
        assert bad_year.details["reason"] == "invalid_arguments"

        # CLI surfaces.
        root = host.run_command("ipsc", {})
        assert root.status == 0 and "Usage: eva ipsc" in root.text

        status_json = host.run_command("ipsc status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "ipsc-desk"
        status_text = host.run_command("ipsc status", {})
        assert status_text.status == 0 and "IPSC Desk" in status_text.text

        news_json = host.run_command("ipsc news", {"limit": 2, "json": True})
        assert news_json.status == 0
        assert json.loads(news_json.text)["count"] == 2
        news_text = host.run_command("ipsc news", {"limit": 2})
        assert news_text.status == 0 and "Anti-Doping Rules" in news_text.text

        pages_text = host.run_command("ipsc pages", {"query": "rules", "limit": 2})
        assert pages_text.status == 0 and "Rules FAQs" in pages_text.text
        pages_json = host.run_command("ipsc pages", {"query": "rules", "json": True})
        assert pages_json.status == 0
        assert json.loads(pages_json.text)["results"][0]["url"].endswith("rules-faqs/")

        results_text = host.run_command("ipsc results", {"limit": 2})
        assert results_text.status == 0 and "christmas Match" in results_text.text
        results_json = host.run_command("ipsc results", {"year": 2026, "limit": 1, "json": True})
        assert results_json.status == 0
        payload = json.loads(results_json.text)
        assert payload["year"] == 2026 and payload["count"] == 1

        cal_text = host.run_command("ipsc calendar", {"country": "CA", "limit": 2})
        assert cal_text.status == 0 and "Smedjans GK JAN" in cal_text.text
        cal_json = host.run_command("ipsc calendar", {"country": "CA", "limit": 2, "json": True})
        assert cal_json.status == 0
        assert json.loads(cal_json.text)["results"][0]["url"].startswith("https://ipsc-calendar.com/match/")

        # CLI errors exit 1 with a leading ✗.
        bad_limit = host.run_command("ipsc news", {"limit": 99})
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        assert "limit" in bad_limit.text
        bad_query = host.run_command("ipsc pages", {"query": "   "})
        assert bad_query.status == 1 and bad_query.text.startswith("✗")
        bad_country_cli = host.run_command("ipsc calendar", {"country": "Canada"})
        assert bad_country_cli.status == 1 and bad_country_cli.text.startswith("✗")
        bad_year_cli = host.run_command("ipsc results", {"year": 1999})
        assert bad_year_cli.status == 1 and bad_year_cli.text.startswith("✗")
