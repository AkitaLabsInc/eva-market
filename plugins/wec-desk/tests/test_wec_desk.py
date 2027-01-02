"""WEC Desk: manifest, status, HTML parsers, HTTP transport, tools and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from wec_desk_fixtures import (
    NOW,
    WEC_HOME_HTML,
    WEC_NEWS_PAGE1_HTML,
    WEC_NEWS_PAGE2_HTML,
    WEC_RACE_HTML,
    WEC_RACE_MINIMAL_HTML,
    WEC_RESULTS_EMPTY_HTML,
    WEC_RESULTS_HTML,
    WEC_STANDINGS_EMPTY_HTML,
    WEC_STANDINGS_HTML,
    FakeResponse,
    _fetcher,
    _services,
)
from wec_desk_test_support import ROOT, load_package, submodule


def _store(tmp_path, routes, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.WecDeskStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW
    )
    return store, calls


def _all_routes(store_mod):
    return [
        ("/en/news/?page=2", WEC_NEWS_PAGE2_HTML),
        ("/en/news/", WEC_NEWS_PAGE1_HTML),
        ("/en/page/manufacturers-classification", WEC_STANDINGS_HTML),
        ("/en/page/resultats-1", WEC_RESULTS_HTML),
        ("/en/race/qatar-1812km-2027", WEC_RACE_HTML),
        ("https://www.fiawec.com/en/", WEC_HOME_HTML),
    ]


def test_manifest_tools_cli_and_files():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "wec_news",
        "wec_race",
        "wec_races",
        "wec_results",
        "wec_standings",
        "wec_status",
    ]
    assert module.TOOLSET == "wec-desk"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: wec-desk" in text
    assert "label: WEC Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "OpenWEC" in text and "proprietary" in text
    assert "/en/calendar" in text and "404" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "wec",
        "wec news",
        "wec race",
        "wec races",
        "wec results",
        "wec standings",
        "wec status",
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
    assert (ROOT / "tests" / "wec_desk_test_support.py").is_file()


def test_status_sources_limits_and_limitations(tmp_path):
    store_mod = submodule("store")
    result = store_mod.WecDeskStore(_services(tmp_path)).status()

    assert result["ok"] is True
    assert result["plugin"] == "wec-desk"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "wec-desk"
    assert result["verified_on"] == "2027-01-02"
    assert result["keyless"] is True
    sources = result["sources"]
    for key in (
        "official_news_html",
        "official_race_pages",
        "official_calendar_links",
        "official_standings_html",
        "official_results_html",
    ):
        assert sources[key]["verified"] is True
        assert "Allow: /" in sources[key]["robots"]
    assert sources["openwec_api"]["used"] is False
    assert "proprietary" in sources["openwec_api"]["note"]
    assert "no use without agreement" in sources["openwec_api"]["note"]
    assert sources["openwec_api"]["url"] == "https://api.openwec.com"
    assert result["availability"]["official_timing_json"] is False
    limits = result["limits"]
    assert limits["news_limit_max"] == 15
    assert limits["races_limit_max"] == 30
    joined = " ".join(result["limitations"])
    assert "OpenWEC" in joined
    assert "not bypassed" in joined
    assert "404" in joined
    assert "live components" in joined
    # robots are respected and only fiawec endpoints are exposed.
    for endpoint in result["endpoints"].values():
        if isinstance(endpoint, str):
            assert endpoint.startswith("https://www.fiawec.com/")


def test_news_parsing_order_dedupe_pages_and_limits(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(
        tmp_path,
        [("/en/news/?page=2", WEC_NEWS_PAGE2_HTML), ("/en/news/", WEC_NEWS_PAGE1_HTML)],
    )
    result = store.news(limit=4)
    assert result["ok"] is True
    assert result["count"] == 4
    assert result["pages_fetched"] == 2
    titles = [item["title"] for item in result["results"]]
    assert titles == [
        "Hypercar Season Review: Toyota returns to the top",
        "LMGT3 Season Review: Corvette curtails Porsche’s reign",
        "Team WRT rings the changes with new-look #84 BMW line-up",
        "Ford unveils GT41 as America’s race team vows to go like hell",
    ]
    urls = [item["url"] for item in result["results"]]
    assert urls[0] == "https://www.fiawec.com/en/news/hypercar-season-review-toyota-returns-to-the-top/14003"
    assert urls[1] == "https://www.fiawec.com/en/news/lmgt3-season-review-corvette-curtails-porsche-s-reign/14002"
    assert urls[2] == "https://www.fiawec.com/en/news/team-wrt-rings-the-changes-with-new-look-84-bmw-line-up/14001"
    assert all(set(item) == {"title", "url"} for item in result["results"])
    assert [c["url"] for c in calls][0] == "https://www.fiawec.com/en/news/"
    assert "EvaWecDesk/" in calls[0]["headers"]["User-Agent"]
    assert "text/html" in calls[0]["headers"]["Accept"]

    store2, calls2 = _store(
        tmp_path,
        [("/en/news/?page=2", WEC_NEWS_PAGE2_HTML), ("/en/news/", WEC_NEWS_PAGE1_HTML)],
    )
    short = store2.news(limit=2)
    assert short["count"] == 2 and short["pages_fetched"] == 1
    assert len(calls2) == 1

    # Default limit is 10; only page 2 is requested when needed.
    store3, _ = _store(
        tmp_path,
        [("/en/news/?page=2", WEC_NEWS_PAGE2_HTML), ("/en/news/", WEC_NEWS_PAGE1_HTML)],
    )
    defaulted = store3.news()
    assert defaulted["limit"] == 10 and defaulted["count"] == 5

    store4, _ = _store(tmp_path, [("/en/news/", WEC_NEWS_PAGE1_HTML)])
    topped = store4.news(limit=3)
    assert topped["count"] == 3
    # No "See more"-style empty page requested: page 2 returns same items once and stops.
    store5, _ = _store(
        tmp_path,
        [("/en/news/?page=2", WEC_NEWS_PAGE1_HTML), ("/en/news/", WEC_NEWS_PAGE1_HTML)],
    )
    assert store5.news(limit=15)["count"] == 3

    for bad in (0, 16, -1, True, "abc", 1.5):
        with pytest.raises(store_mod.WecDeskError) as excinfo:
            store.news(limit=bad)
        assert excinfo.value.reason == "invalid_arguments"
    # Numeric strings are accepted (CLI/test mapping may pass them).
    assert store.news(limit="12")["limit"] == 12


def test_races_parsing_filtering_and_validation(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(tmp_path, [("https://www.fiawec.com/en/", WEC_HOME_HTML)])
    result = store.races()
    assert result["season"] == "2027"
    assert result["total"] == 3
    assert result["count"] == 3
    assert result["results"] == [
        {
            "name": "Qatar 1812km 2027",
            "url": "https://www.fiawec.com/en/race/qatar-1812km-2027",
            "date": "2027-03-27",
            "country_code": "QAT",
            "slug": "qatar-1812km-2027",
        },
        {
            "name": "6 Hours of Imola 2027",
            "url": "https://www.fiawec.com/en/race/6-hours-of-imola-2027",
            "date": "2027-04-11",
            "country_code": "ITA",
            "slug": "6-hours-of-imola-2027",
        },
        {
            "name": "24 Hours of Le Mans 2027",
            "url": "https://www.fiawec.com/en/race/24-hours-of-le-mans-2027",
            "date": "2027-06-12",
            "country_code": "FRA",
            "slug": "24-hours-of-le-mans-2027",
        },
    ]
    filtered = store.races(query="imola")
    assert filtered["matched"] == 1 and filtered["results"][0]["slug"] == "6-hours-of-imola-2027"
    assert store.races(query="qat")["matched"] == 1
    assert store.races(query="  ").get("query") is None
    limited = store.races(query="2027", limit=2)
    assert limited["count"] == 2 and limited["matched"] == 3 and limited["limit"] == 2
    for bad in (0, 31, True, "x"):
        with pytest.raises(store_mod.WecDeskError) as excinfo:
            store.races(limit=bad)
        assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store.races(query="x" * 101)
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store.races(query="bad\x00query")
    assert excinfo.value.reason == "invalid_arguments"

    # A page without any season links is an upstream structure change.
    store2, _ = _store(tmp_path, [("https://www.fiawec.com/en/", "<html><body>nothing</body></html>")])
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store2.races()
    assert excinfo.value.reason == "bad_upstream_response"


def test_race_page_parsing_slug_forms_and_errors(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(tmp_path, [("/en/race/qatar-1812km-2027", WEC_RACE_HTML)])
    result = store.race(race="qatar-1812km-2027")
    assert result["ok"] is True
    assert result["url"] == "https://www.fiawec.com/en/race/qatar-1812km-2027"
    assert result["name"] == "Qatar 1812km"
    assert result["full_name"] == "WEC Qatar 1812km 2027"
    assert result["date"] == "2027-03-23"
    assert result["end_date"] == "2027-03-27"
    assert result["date_text"] == "From 25 to 27 March 2027"
    assert result["circuit"] == "Lusail International Circuit"
    assert result["address"] == "Doha, QAT"
    assert result["description_short"].startswith("Qatar 1812km 2027 at Lusail International Circuit")
    assert "&amp;" not in result["description_short"]
    assert result["title"].startswith("Qatar 1812km 2027: Schedule")
    assert result["schedule"] == [
        {"name": "Free Practice 1 - Qatar 1812km", "start": "2027-03-25T00:00:00+01:00", "end": None},
        {"name": "Hyperpole - HYPERCAR - Qatar 1812km", "start": "2027-03-26T18:00:00+01:00", "end": None},
    ]
    assert result["fetched_at"] == "2027-01-15T08:00:00Z"

    for value in (
        "/en/race/qatar-1812km-2027",
        "https://www.fiawec.com/en/race/qatar-1812km-2027",
        "  https://www.fiawec.com/en/race/qatar-1812km-2027/  ",
    ):
        again = store.race(race=value)
        assert again["url"] == result["url"]
        assert again["name"] == result["name"]

    for bad in (
        "",
        "   ",
        "qatar-1812km-2027/extra",
        "../etc/passwd",
        "qatar_1812km",
        "QATA 1812",
        "https://www.fiawec.com/en/race/qatar-1812km-2027?x=1",
        "https://evil.example/en/race/qatar-1812km-2027",
        "http://www.fiawec.com/en/race/qatar-1812km-2027",
        "https://www.fiawec.com/en/page/resultats-1",
        "bad\x00slug",
    ):
        with pytest.raises(store_mod.WecDeskError) as excinfo:
            store.race(race=bad)
        assert excinfo.value.reason == "invalid_arguments", bad

    # Minimal page without JSON-LD still yields the parsed h1/title.
    store2, _ = _store(tmp_path, [("/en/race/mystery-race-2027", WEC_RACE_MINIMAL_HTML)])
    minimal = store2.race(race="mystery-race-2027")
    assert minimal["name"] == "Mystery Race"
    assert minimal["title"] == "Mystery Race 2027 | FIA WEC"
    assert minimal["date"] is None and minimal["circuit"] is None
    assert minimal["description_short"] is None and minimal["schedule"] == []

    store3, _ = _store(tmp_path, [("/en/race/empty-2027", "<html><body></body></html>")])
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store3.race(race="empty-2027")
    assert excinfo.value.reason == "bad_upstream_response"


def test_standings_parsing_and_errors(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(
        tmp_path, [("/en/page/manufacturers-classification", WEC_STANDINGS_HTML)]
    )
    result = store.standings()
    assert result["ok"] is True
    assert result["season"] == 2026
    assert result["count"] == 2
    tables = result["tables"]
    assert tables[0]["title"] == "FIA Hypercar World Endurance Manufacturers’ Championship"
    assert tables[0]["headers"] == ["Pos.", "Manufacturer", "6 Hours of Imola 2026", "24 Hours of Le Mans 2026", "Total points"]
    assert tables[0]["rounds"] == [
        {
            "slug": "6-hours-of-imola-2026",
            "name": "6 Hours of Imola 2026",
            "url": "https://www.fiawec.com/en/race/6-hours-of-imola-2026",
            "label": None,
        },
        {
            "slug": "24-hours-of-le-mans-2026",
            "name": "24 Hours of Le Mans 2026",
            "url": "https://www.fiawec.com/en/race/24-hours-of-le-mans-2026",
            "label": "Race pts",
        },
    ]
    assert tables[0]["row_count"] == 2
    assert tables[0]["rows"] == [
        {"pos": 1, "name": "TOYOTA", "round_points": ["40", "80"], "total_points": 215},
        {"pos": 2, "name": "BMW", "round_points": ["16", "36 +1"], "total_points": 172},
    ]
    assert tables[1]["title"] == "FIA Hypercar World Endurance Drivers Championship"
    assert tables[1]["headers"] == ["Pos.", "Man.", "N°", "Drivers", "6 Hours of Imola 2026", "24 Hours of Le Mans 2026", "Total points"]
    assert tables[1]["rows"][0] == {
        "pos": 1,
        "name": "Brendon HARTLEY , Ryō HIRAKAWA",
        "number": "#8",
        "round_points": ["25", "50"],
        "total_points": 115,
    }

    store2, _ = _store(
        tmp_path, [("/en/page/manufacturers-classification", WEC_STANDINGS_EMPTY_HTML)]
    )
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store2.standings()
    assert excinfo.value.reason == "bad_upstream_response"

    store3, _ = _store(
        tmp_path,
        [
            (
                "/en/page/manufacturers-classification",
                '<table class="table-standing"><thead><tr><th>Pos.</th><th>Other</th></tr></thead><tbody><tr><td>1</td><td>x</td></tr></tbody></table>',
            )
        ],
    )
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store3.standings()
    assert excinfo.value.reason == "bad_upstream_response"


def test_results_parsing_and_errors(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(tmp_path, [("/en/page/resultats-1", WEC_RESULTS_HTML)])
    result = store.results()
    assert result["ok"] is True
    assert result["season"] == "2026"
    assert result["event"] == "ITALY"
    assert result["session"] == "RACE"
    assert result["category"] == "HYPERCAR"
    assert result["table_title"] == "Hypercar - Final"
    assert result["count"] == 2
    assert result["headers"][:4] == ["Pos.", "Competitors", "N°", "Team"]
    assert result["results"][0] == {
        "pos": 1,
        "number": "#38",
        "team": "CADILLAC HERTZ TEAM JOTA",
        "laps": "191",
        "total_time": "6:01:33.199",
        "gap": "-",
        "interval": "-",
        "avg_kmh": "199.48",
        "best_lap": "1:34.874",
        "on": "155",
    }
    assert result["results"][1]["pos"] == 2
    assert result["results"][1]["gap"] == "5.607"

    store2, _ = _store(tmp_path, [("/en/page/resultats-1", WEC_RESULTS_EMPTY_HTML)])
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store2.results()
    assert excinfo.value.reason == "bad_upstream_response"

    # Table without a Team column is reported as a structure change.
    store3, _ = _store(
        tmp_path,
        [
            (
                "/en/page/resultats-1",
                '<table class="table-standing"><thead><tr><th>Pos.</th><th>Name</th></tr></thead><tbody><tr><td>1</td><td>x</td></tr></tbody></table>',
            )
        ],
    )
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store3.results()
    assert excinfo.value.reason == "bad_upstream_response"


def test_http_transport_with_monkeypatched_urlopen(tmp_path, monkeypatch):
    store_mod = submodule("store")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append({"url": request.full_url, "timeout": timeout, "headers": dict(request.header_items())})
        return FakeResponse(WEC_NEWS_PAGE1_HTML.encode("utf-8"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.WecDeskStore(_services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW)
    result = store.news(limit=2)
    assert result["count"] == 2
    assert seen[0]["url"] == "https://www.fiawec.com/en/news/"
    assert seen[0]["timeout"] == 9.0
    assert seen[0]["headers"]["User-agent"].startswith("EvaWecDesk/0.1")

    # Settings out of range are clamped.
    seen.clear()
    clamped = store_mod.WecDeskStore(_services(tmp_path, request_timeout_seconds=999), clock=lambda: NOW)
    clamped.news(limit=1)
    assert seen[0]["timeout"] == 120.0

    # HTTP error mapping.
    for code, expected in ((404, "HTTP 404"), (429, "HTTP 429"), (403, "HTTP 403"), (503, "HTTP 503")):
        def failing(request, timeout=None, code=code):
            raise urllib.error.HTTPError(request.full_url, code, "err", {}, None)

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", failing)
        with pytest.raises(store_mod.WecDeskError) as excinfo:
            store.news(limit=1)
        assert excinfo.value.reason == "http"
        assert excinfo.value.status == code
        assert expected in str(excinfo.value)

    def network_error(request, timeout=None):
        raise urllib.error.URLError("boom")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", network_error)
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store.news(limit=1)
    assert excinfo.value.reason == "network"

    def timeout_error(request, timeout=None):
        raise TimeoutError("slow")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", timeout_error)
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store.news(limit=1)
    assert excinfo.value.reason == "network"

    # Oversized response.
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store.news(limit=1)
    assert excinfo.value.reason == "too_large"


def test_fetch_refuses_unexpected_urls(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(tmp_path, [])
    for url in (
        "https://evil.example/en/news/",
        "http://www.fiawec.com/en/news/",
        "https://api.openwec.com/v1/",
        "https://www.fiawec.com/fr/news/",
    ):
        with pytest.raises(store_mod.WecDeskError) as excinfo:
            store._fetch_html("test", url)
        assert excinfo.value.reason == "invalid_arguments"
    assert calls == []
    # Injected fetcher errors map to network; unexpected return types are rejected.
    store2 = store_mod.WecDeskStore(
        _services(tmp_path), fetcher=lambda url, headers: (_ for _ in ()).throw(ValueError("x")), clock=lambda: NOW
    )
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store2.news(limit=1)
    assert excinfo.value.reason == "network"
    store3 = store_mod.WecDeskStore(
        _services(tmp_path), fetcher=lambda url, headers: 123, clock=lambda: NOW
    )
    with pytest.raises(store_mod.WecDeskError) as excinfo:
        store3.news(limit=1)
    assert excinfo.value.reason == "bad_upstream_response"


def test_tool_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    # Handler-level validation returns ToolError (never raises).
    bad_race = tools_mod.race(services, tools_mod.RaceParams(race="../secret"))
    assert isinstance(bad_race, ToolError)
    assert bad_race.details["reason"] == "invalid_arguments"
    # Force a transport failure for every network handler.
    def boom(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", boom)
    for call, args in (
        (tools_mod.news, tools_mod.NewsParams(limit=5)),
        (tools_mod.races, tools_mod.RacesParams(query="qatar", limit=5)),
        (tools_mod.race, tools_mod.RaceParams(race="qatar-1812km-2027")),
    ):
        result = call(services, args)
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "network"
    for call in (tools_mod.standings, tools_mod.results):
        result = call(services)
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "network"

    status = tools_mod.status(services)
    assert isinstance(status, dict) and status["plugin"] == "wec-desk"

    # Unexpected internal exceptions are converted to a generic ToolError.
    def explode(*args, **kwargs):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(store_mod.WecDeskStore, "results", explode)
    unexpected = tools_mod.results(services)
    assert isinstance(unexpected, ToolError)
    assert unexpected.details["reason"] == "error"
    assert "secret internals" not in unexpected.message


def test_helpers_and_url_filters():
    store_mod = submodule("store")
    assert store_mod._slug_name("qatar-1812km-2027") == "Qatar 1812km 2027"
    assert store_mod._slug_name("6-hours-of-imola-2027") == "6 Hours of Imola 2027"
    assert store_mod._slug_name("24-hours-of-le-mans-2027") == "24 Hours of Le Mans 2027"
    assert store_mod._race_slug_from_href("/en/race/qatar-1812km-2027") == "qatar-1812km-2027"
    assert store_mod._race_slug_from_href("https://www.fiawec.com/en/race/6-hours-of-imola-2027/") == "6-hours-of-imola-2027"
    assert store_mod._race_slug_from_href("https://evil.example/en/race/x-2027") is None
    assert store_mod._race_slug_from_href("/en/race/calendar/5043") is None
    assert store_mod._race_slug_from_href("javascript:alert(1)") is None
    assert (
        store_mod._news_url_from_href("/en/news/foo-bar/14003")
        == "https://www.fiawec.com/en/news/foo-bar/14003"
    )
    assert store_mod._news_url_from_href("/en/news/?tags%5B%5D=LMGT3") is None
    assert store_mod._news_url_from_href("https://evil.example/en/news/foo/1") is None
    assert store_mod._short_text("a" * 300, 20).endswith("…")
    assert len(store_mod._short_text("a" * 300, 20)) <= 21


def test_testhost_tools_and_cli_end_to_end(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        for fragment, payload in _all_routes(store_mod):
            if fragment in url:
                return FakeResponse(payload.encode("utf-8"))
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    fake_services = FakeServices(
        profile_home=tmp_path, settings={"request_timeout_seconds": 9}
    )
    with TestHost(module.plugin, services=fake_services, plugin_id="wec-desk") as host:
        status = host.call_tool("wec_status", {})
        assert status["plugin"] == "wec-desk"
        assert status["verified_on"] == "2027-01-02"

        news = host.call_tool("wec_news", {"limit": 2})
        assert news["count"] == 2
        assert news["results"][0]["title"].startswith("Hypercar Season Review")

        races = host.call_tool("wec_races", {"query": "imola"})
        assert races["matched"] == 1
        assert races["results"][0]["slug"] == "6-hours-of-imola-2027"

        race = host.call_tool("wec_race", {"race": "qatar-1812km-2027"})
        assert race["name"] == "Qatar 1812km"
        assert race["circuit"] == "Lusail International Circuit"

        standings = host.call_tool("wec_standings", {})
        assert standings["season"] == 2026 and standings["count"] == 2

        results = host.call_tool("wec_results", {})
        assert results["count"] == 2 and results["table_title"] == "Hypercar - Final"

        # ToolParams schema rejections (strict, extra=forbid).
        for tool_name, payload in (
            ("wec_news", {"limit": 0}),
            ("wec_news", {"limit": 16}),
            ("wec_news", {"extra": 1}),
            ("wec_races", {"limit": 31}),
            ("wec_races", {"query": "x" * 101}),
            ("wec_race", {"race": ""}),
            ("wec_race", {}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, payload)

        # Handler-level validation returns ToolError.
        whitespace = host.call_tool("wec_race", {"race": "   "})
        assert isinstance(whitespace, ToolError)
        assert whitespace.details["reason"] == "invalid_arguments"
        weird = host.call_tool("wec_races", {"query": "   "})
        assert isinstance(weird, dict)  # blank optional query is treated as absent

        # CLI surfaces.
        root = host.run_command("wec", {})
        assert root.status == 0 and "Usage: eva wec" in root.text

        status_json = host.run_command("wec status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "wec-desk"
        status_text = host.run_command("wec status", {})
        assert status_text.status == 0 and "WEC Desk" in status_text.text

        news_json = host.run_command("wec news", {"limit": 2, "json": True})
        assert news_json.status == 0
        payload = json.loads(news_json.text)
        assert payload["count"] == 2
        news_text = host.run_command("wec news", {"limit": 2})
        assert news_text.status == 0 and "Hypercar Season Review" in news_text.text

        races_text = host.run_command("wec races", {"query": "imola"})
        assert races_text.status == 0 and "6 Hours of Imola 2027" in races_text.text
        races_json = host.run_command("wec races", {"json": True, "limit": 1})
        assert races_json.status == 0 and json.loads(races_json.text)["count"] == 1

        race_text = host.run_command("wec race", {"race": "qatar-1812km-2027"})
        assert race_text.status == 0
        assert "Qatar 1812km" in race_text.text and "Lusail International Circuit" in race_text.text
        race_json = host.run_command("wec race", {"race": "qatar-1812km-2027", "json": True})
        assert race_json.status == 0 and json.loads(race_json.text)["name"] == "Qatar 1812km"

        standings_text = host.run_command("wec standings", {})
        assert standings_text.status == 0 and "TOYOTA" in standings_text.text
        standings_json = host.run_command("wec standings", {"json": True})
        assert standings_json.status == 0

        results_text = host.run_command("wec results", {})
        assert results_text.status == 0 and "CADILLAC HERTZ TEAM JOTA" in results_text.text
        results_json = host.run_command("wec results", {"json": True})
        assert results_json.status == 0

        # CLI errors exit 1 with a leading ✗.
        bad_limit = host.run_command("wec news", {"limit": 99})
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        assert "limit" in bad_limit.text
        bad_race = host.run_command("wec race", {"race": "../etc"})
        assert bad_race.status == 1 and bad_race.text.startswith("✗")
        bad_query = host.run_command("wec races", {"query": "x" * 101})
        assert bad_query.status == 1 and bad_query.text.startswith("✗")
