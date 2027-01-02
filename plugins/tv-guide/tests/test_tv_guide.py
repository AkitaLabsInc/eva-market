"""TV Guide tests: TVmaze schedule, search, show details, transport and CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from tv_guide_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 5, 45, tzinfo=UTC).timestamp()

WEB_SCHEDULE_FIXTURE = [
    {
        "id": 3873171,
        "url": "https://www.tvmaze.com/episodes/3873171/abc-news-live-weekend-2027-01-02-episode-1",
        "name": "Episode 1",
        "season": 2027,
        "number": 1,
        "airdate": "2027-01-02",
        "airtime": "10:00",
        "airstamp": "2027-01-02T15:00:00+00:00",
        "runtime": None,
        "summary": None,
        "_embedded": {
            "show": {
                "id": 78500,
                "url": "https://www.tvmaze.com/shows/78500/abc-news-live-weekend",
                "name": "ABC News Live Weekend",
                "genres": [],
                "network": None,
                "webChannel": {
                    "id": 616,
                    "name": "ABC News Live",
                    "country": {"name": "United States", "code": "US"},
                },
                "summary": "<p>Weekend <b>news</b>.</p>",
            }
        },
    },
    {
        "id": 5001,
        "url": "https://www.tvmaze.com/episodes/5001/example-drama",
        "name": "Pilot",
        "season": 1,
        "number": 2,
        "airtime": "20:00",
        "airstamp": "2027-01-02T20:00:00-05:00",
        "runtime": 60,
        "summary": "<p>A <b>dramatic</b> premiere &amp; more.</p>",
        "_embedded": {
            "show": {
                "id": 42,
                "url": "https://www.tvmaze.com/shows/42/example-drama",
                "name": "Example Drama",
                "genres": ["Drama", "Mystery"],
                "network": {"id": 2, "name": "CBS", "country": {"code": "US", "name": "United States"}},
                "webChannel": None,
                "summary": "<p>Show summary.</p>",
            }
        },
    },
    {
        "id": 5002,
        "url": "https://www.tvmaze.com/episodes/5002/streaming-comedy",
        "name": "Web Episode",
        "season": 1,
        "number": 3,
        "airtime": "12:30",
        "airstamp": "2027-01-02T12:30:00+00:00",
        "runtime": 30,
        "summary": None,
        "_embedded": {
            "show": {
                "id": 43,
                "url": "https://www.tvmaze.com/shows/43/streaming-comedy",
                "name": "Streaming Comedy",
                "genres": ["Comedy"],
                "network": None,
                "webChannel": {"id": 310, "name": "Netflix", "country": None},
                "summary": None,
            }
        },
    },
    "not-a-dict",
]

SEARCH_FIXTURE = [
    {
        "score": 0.898,
        "show": {
            "id": 44933,
            "url": "https://www.tvmaze.com/shows/44933/severance",
            "name": "Severance",
            "genres": ["Drama", "Science-Fiction", "Mystery"],
            "status": "Running",
            "premiered": "2022-02-18",
            "network": None,
            "webChannel": {"id": 310, "name": "Apple TV", "country": None},
            "summary": "<p>Mark Scout leads a team &amp; discovers a mystery.</p>",
        },
    },
    {
        "score": 0.5,
        "show": {
            "id": 7,
            "url": "https://www.tvmaze.com/shows/7/network-show",
            "name": "Network Show",
            "genres": ["Drama"],
            "status": "Ended",
            "premiered": "2001-01-01",
            "network": {"id": 2, "name": "CBS", "country": {"code": "US"}},
            "webChannel": None,
            "summary": None,
        },
    },
    {"score": 0.1, "show": {"name": "Missing id and url"}},
    "malformed",
]


def _episode(episode_id, name, number, airstamp, season=1, runtime=45):
    return {
        "id": episode_id,
        "url": f"https://www.tvmaze.com/episodes/{episode_id}/demo",
        "name": name,
        "season": season,
        "number": number,
        "airdate": airstamp[:10],
        "airtime": airstamp[11:16],
        "airstamp": airstamp,
        "runtime": runtime,
        "summary": "<p>Episode <b>summary</b>.</p>",
    }


SHOW_FIXTURE = {
    "id": 44933,
    "url": "https://www.tvmaze.com/shows/44933/severance",
    "name": "Severance",
    "type": "Scripted",
    "language": "English",
    "genres": ["Drama", "Science-Fiction", "Mystery"],
    "status": "Running",
    "premiered": "2022-02-18",
    "ended": None,
    "runtime": None,
    "averageRuntime": 49,
    "network": None,
    "webChannel": {"id": 310, "name": "Apple TV", "country": None},
    "rating": {"average": 7.7},
    "officialSite": "https://tv.apple.com/show/severance/example",
    "summary": "<p>Mark Scout leads a team.</p>",
    "image": {"medium": "https://static.tvmaze.com/medium.jpg", "original": "https://static.tvmaze.com/original.jpg"},
    "_links": {
        "self": {"href": "https://api.tvmaze.com/shows/44933"},
        "previousepisode": {"href": "https://api.tvmaze.com/episodes/2001", "name": "Previous"},
        "nextepisode": {"href": "https://api.tvmaze.com/episodes/2002", "name": "Next"},
    },
    "_embedded": {
        "episodes": [
            _episode(2002, "Next", 2, "2027-01-05T12:00:00+00:00"),
            _episode(2001, "Previous", 1, "2026-12-20T12:00:00+00:00"),
            _episode(1999, "Older", 0, "2026-12-01T12:00:00+00:00"),
        ]
    },
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, dict(headers)))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, BaseException):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(routes, tmp_path, clock=NOW, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.TvGuideStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: clock
    )
    return store, calls


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["tv_schedule", "tv_search", "tv_show", "tv_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "tv-guide"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for snippet in (
        "name: tv-guide",
        "label: TV Guide",
        "kind: standalone",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "manifest_version: 2",
        'requires_hermes: ">=1.1.0"',
        "provides_hooks: []",
        "provides_middleware: []",
        "  request_timeout_seconds:",
    ):
        assert snippet in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["tv", "tv schedule", "tv search", "tv show", "tv status"]


def test_status_reports_sources_countries_timeout_and_limits(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(
        store_mod,
        "fetch_json",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")),
    )
    result = store_mod.status(_services(tmp_path, request_timeout_seconds=45))
    assert result["ok"] is True
    assert result["plugin"] == "tv-guide"
    assert result["version"] == "0.1.0"
    assert result["key_required"] is False
    assert "schedule/web" in result["sources"]["web_schedule"]
    assert result["sources"]["web_schedule"].startswith("https://api.tvmaze.com/")
    assert result["sources"]["search"].startswith("https://api.tvmaze.com/")
    assert "US" in result["supported_countries"]
    assert "GB" in result["supported_countries"]
    assert "not UK" in result["supported_countries_note"]
    assert "GB" in result["countries_note"]
    assert result["request_timeout_seconds"] == 45
    assert result["timeouts"]["request_timeout_seconds"] == 45
    assert result["limits"]["max_schedule_limit"] == 50
    assert result["limits"]["max_search_limit"] == 20
    assert "not a full cable" in result["note"]

    high = store_mod.status(_services(tmp_path, request_timeout_seconds=999))
    assert high["request_timeout_seconds"] == 120
    low = store_mod.status(_services(tmp_path, request_timeout_seconds=0))
    assert low["request_timeout_seconds"] == 1


def test_schedule_normalizes_filters_genre_and_limits(tmp_path):
    store, calls = _store({"schedule/web": WEB_SCHEDULE_FIXTURE}, tmp_path)
    result = store.schedule()
    assert result["ok"] is True
    assert result["country"] == "US"
    assert result["date"] == "2027-01-02"
    assert result["limit"] == 50
    assert result["total"] == 4 and result["skipped"] == 1
    assert result["matched"] == 3 and result["count"] == 3
    assert result["truncated"] is False
    assert result["items"] is result["episodes"]
    assert result["fetched_at"] == "2027-01-02T05:45:00Z"

    first = result["items"][0]
    assert first == {
        "show_id": 78500,
        "title": "ABC News Live Weekend",
        "episode_title": "Episode 1",
        "season": 2027,
        "number": 1,
        "airtime": "10:00",
        "airstamp": "2027-01-02T15:00:00Z",
        "runtime_min": None,
        "network": "ABC News Live",
        "channel": "ABC News Live",
        "country": "US",
        "summary_short": None,
        "url": "https://www.tvmaze.com/episodes/3873171/abc-news-live-weekend-2027-01-02-episode-1",
    }
    second = result["items"][1]
    assert second["show_id"] == 42 and second["title"] == "Example Drama"
    assert second["episode_title"] == "Pilot"
    assert second["airstamp"] == "2027-01-03T01:00:00Z"  # 20:00-05:00 -> UTC
    assert second["runtime_min"] == 60
    assert second["network"] == "CBS" and second["channel"] is None
    assert second["country"] == "US"
    assert second["summary_short"] == "A dramatic premiere & more."
    assert result["items"][2]["network"] == "Netflix"
    assert result["items"][2]["channel"] == "Netflix"
    assert result["items"][2]["country"] == "US"  # global web channel falls back to requested country

    url, headers = calls[0]
    assert url == "https://api.tvmaze.com/schedule/web?date=2027-01-02&country=US"
    assert headers["User-Agent"].startswith("EvaTvGuide/0.1")
    assert headers["Accept"] == "application/json"
    assert "not a full cable" in result["note"]

    drama = store.schedule(genre="drama")
    assert [item["show_id"] for item in drama["items"]] == [42]
    assert drama["matched"] == 1 and drama["truncated"] is False

    limited = store.schedule(limit=2)
    assert limited["count"] == 2 and limited["matched"] == 3 and limited["truncated"] is True


def test_schedule_country_date_and_empty_results(tmp_path):
    store, calls = _store({"schedule/web": []}, tmp_path)
    result = store.schedule(country="ca", date="2027-01-02")
    assert result["ok"] is True and result["country"] == "CA"
    assert result["items"] == [] and result["count"] == 0
    assert "not a full cable" in result["note"]
    url = calls[0][0]
    assert url.startswith("https://api.tvmaze.com/schedule/web?")
    assert _query(url) == {"date": ["2027-01-02"], "country": ["CA"]}
    # Omitted date defaults to today UTC via the injected clock.
    store.schedule()
    assert _query(calls[1][0])["date"] == ["2027-01-02"]


def test_schedule_validation_errors_return_tool_errors(tmp_path):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    store = store_mod.TvGuideStore(services, fetcher=lambda *a: [])

    for kwargs, reason in [
        ({"country": "UK"}, "invalid_country"),
        ({"country": "USA"}, "invalid_country"),
        ({"date": "2027-2-1"}, "invalid_date"),
        ({"date": "2027-02-30"}, "invalid_date"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 51}, "invalid_limit"),
        ({"limit": True}, "invalid_limit"),
        ({"limit": 1.5}, "invalid_limit"),
        ({"genre": 3}, "invalid_arguments"),
    ]:
        with pytest.raises(store_mod.TvGuideError) as excinfo:
            store.schedule(**kwargs)
        assert excinfo.value.reason == reason, kwargs

    result = tools.schedule(services, tools.TvScheduleParams(country="US", limit=51))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_limit"


def test_schedule_bad_and_transport_errors(tmp_path):
    store_mod = submodule("store")
    store, _ = _store({"schedule/web": {"error": "down"}}, tmp_path)
    with pytest.raises(store_mod.TvGuideError) as excinfo:
        store.schedule()
    assert excinfo.value.reason == "bad_upstream_response"

    store, _ = _store(
        {
            "schedule/web": store_mod.TvGuideError(
                "TVmaze request failed (network error): offline", reason="network_error"
            )
        },
        tmp_path,
    )
    with pytest.raises(store_mod.TvGuideError) as excinfo:
        store.schedule()
    assert excinfo.value.reason == "network_error"

    # Through a tool handler the error is returned, never raised.
    monkeypatch_store = store_mod.TvGuideStore(
        _services(tmp_path), fetcher=lambda *a: {"bad": "payload"}
    )
    tools = submodule("tools")
    original = tools._store
    tools._store = lambda services: monkeypatch_store
    try:
        result = tools.schedule(_services(tmp_path), tools.TvScheduleParams())
    finally:
        tools._store = original
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"


def test_search_normalizes_and_respects_limit(tmp_path):
    store, calls = _store({"search/shows": SEARCH_FIXTURE}, tmp_path)
    result = store.search("severance", limit=10)
    assert result["ok"] is True
    assert result["query"] == "severance"
    assert result["count"] == 2 and result["skipped"] == 2
    assert result["results"] is result["shows"]
    assert result["results"][0] == {
        "id": 44933,
        "name": "Severance",
        "genres": ["Drama", "Science-Fiction", "Mystery"],
        "premiered": "2022-02-18",
        "status": "Running",
        "network": "Apple TV",
        "summary_short": "Mark Scout leads a team & discovers a mystery.",
        "url": "https://www.tvmaze.com/shows/44933/severance",
    }
    assert result["results"][1]["network"] == "CBS"
    url, headers = calls[0]
    assert url.startswith("https://api.tvmaze.com/search/shows?")
    assert _query(url) == {"q": ["severance"]}
    assert headers["User-Agent"].startswith("EvaTvGuide/0.1")

    limited = store.search("severance", limit=1)
    assert limited["count"] == 1
    assert limited["results"][0]["id"] == 44933

    # Spaces and punctuation are URL-encoded safely.
    store.search("Law & Order")
    assert _query(calls[-1][0])["q"] == ["Law & Order"]


def test_search_validation_and_errors(tmp_path):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    store = store_mod.TvGuideStore(services, fetcher=lambda *a: SEARCH_FIXTURE)
    for bad_query in ("", "   ", None, 5):
        with pytest.raises(store_mod.TvGuideError) as excinfo:
            store.search(bad_query)  # type: ignore[arg-type]
        assert excinfo.value.reason == "invalid_query"
    for bad_limit in (0, 21, True, 1.5, "x"):
        with pytest.raises(store_mod.TvGuideError) as excinfo:
            store.search("severance", limit=bad_limit)
        assert excinfo.value.reason == "invalid_limit"
    result = tools.search(services, tools.TvSearchParams(query="", limit=5))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_query"

    bad_store, _ = _store({"search/shows": {"not": "a list"}}, tmp_path)
    with pytest.raises(store_mod.TvGuideError) as excinfo:
        bad_store.search("severance")
    assert excinfo.value.reason == "bad_upstream_response"


def test_show_details_next_last_from_links_and_embedded_episodes(tmp_path):
    store, calls = _store({"shows/44933": SHOW_FIXTURE}, tmp_path)
    result = store.show(44933)
    assert result["ok"] is True
    assert result["show_id"] == 44933
    show = result["show"]
    assert show["id"] == 44933 and show["name"] == "Severance"
    assert show["genres"] == ["Drama", "Science-Fiction", "Mystery"]
    assert show["network"] == "Apple TV"
    assert show["channel"] == "Apple TV"
    assert show["runtime_min"] is None and show["average_runtime_min"] == 49
    assert show["rating"] == 7.7
    assert show["summary_short"] == "Mark Scout leads a team."
    assert show["image"].endswith("medium.jpg")

    assert result["next_episode"]["id"] == 2002
    assert result["next_episode"]["episode_title"] == "Next"
    assert result["next_episode"]["airstamp"] == "2027-01-05T12:00:00Z"
    assert result["last_episode"]["id"] == 2001
    assert result["last_episode"]["episode_title"] == "Previous"
    assert result["last_episode"]["summary_short"] == "Episode summary."

    url, headers = calls[0]
    assert url == "https://api.tvmaze.com/shows/44933?embed=episodes"
    assert headers["User-Agent"].startswith("EvaTvGuide/0.1")

    # Links unavailable: derive nearest future/past episodes by airstamp.
    raw = dict(SHOW_FIXTURE)
    raw["_links"] = {"self": {"href": "https://api.tvmaze.com/shows/44933"}}
    fallback_store, _ = _store({"shows/44933": raw}, tmp_path)
    fallback = fallback_store.show(44933)
    assert fallback["next_episode"]["id"] == 2002
    assert fallback["last_episode"]["id"] == 2001

    # Link not present in the embedded list still yields a minimal episode.
    linked = dict(SHOW_FIXTURE)
    linked["_embedded"] = {"episodes": []}
    linked_store, _ = _store({"shows/44933": linked}, tmp_path)
    minimal = linked_store.show(44933)
    assert minimal["next_episode"] == {
        "id": 2002,
        "episode_title": "Next",
        "season": None,
        "number": None,
        "airdate": None,
        "airtime": None,
        "airstamp": None,
        "runtime_min": None,
        "summary_short": None,
        "url": "https://api.tvmaze.com/episodes/2002",
    }
    assert minimal["last_episode"]["episode_title"] == "Previous"


def test_show_validation_not_found_and_bad_payloads(tmp_path):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    store = store_mod.TvGuideStore(services, fetcher=lambda *a: SHOW_FIXTURE)
    for bad_id in (0, -1, "abc", True, 1.5, None):
        with pytest.raises(store_mod.TvGuideError) as excinfo:
            store.show(bad_id)  # type: ignore[arg-type]
        assert excinfo.value.reason == "invalid_show_id"
    result = tools.show(services, tools.TvShowParams(show_id=0))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_show_id"

    not_found, _ = _store({"shows/999": {"error": "Show not found"}}, tmp_path)
    with pytest.raises(store_mod.TvGuideError) as excinfo:
        not_found.show(999)
    assert excinfo.value.reason == "not_found"

    bad, _ = _store({"shows/999": []}, tmp_path)
    with pytest.raises(store_mod.TvGuideError) as excinfo:
        bad.show(999)
    assert excinfo.value.reason == "bad_upstream_response"

    # Empty show with valid id but missing name is a bad payload.
    bad2, _ = _store({"shows/999": {"id": 999}}, tmp_path)
    with pytest.raises(store_mod.TvGuideError) as excinfo:
        bad2.show(999)
    assert excinfo.value.reason == "bad_upstream_response"


def test_urlopen_transport_headers_timeout_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=27)
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["timeout"] = timeout
        return _FakeResponse(WEB_SCHEDULE_FIXTURE)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = store_mod.TvGuideStore(services, clock=lambda: NOW).schedule(country="CA", date="2027-01-02")
    assert result["ok"] is True and result["country"] == "CA"
    assert captured["url"].startswith("https://api.tvmaze.com/schedule/web?")
    assert captured["timeout"] == 27
    headers = {k.lower(): v for k, v in captured["headers"].items()}
    assert headers["user-agent"].startswith("EvaTvGuide/0.1")
    assert headers["accept"] == "application/json"

    def rate_limited(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, io.BytesIO(b'{"message":"slow down"}')
        )

    monkeypatch.setattr(urllib.request, "urlopen", rate_limited)
    tools = submodule("tools")
    error = tools.schedule(services, tools.TvScheduleParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "rate_limited"
    assert error.details["status"] == 429

    def invalid_json(request, timeout=None):
        return _FakeResponse(b"not json")

    monkeypatch.setattr(urllib.request, "urlopen", invalid_json)
    error = tools.search(services, tools.TvSearchParams(query="severance"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    def oversized(request, timeout=None):
        return _FakeResponse(b"[" + b" " * (store_mod.MAX_BODY_BYTES + 1) + b"]")

    monkeypatch.setattr(urllib.request, "urlopen", oversized)
    error = tools.search(services, tools.TvSearchParams(query="severance"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "response_too_large"

    with pytest.raises(store_mod.TvGuideError) as excinfo:
        store_mod.fetch_json("http://api.tvmaze.com/schedule")
    assert excinfo.value.reason == "invalid_url"


def test_tools_through_testhost_and_cli(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    calls = []

    def fake_fetch(url, headers, *, timeout=15):
        calls.append((url, dict(headers), timeout))
        if "schedule/web" in url:
            return WEB_SCHEDULE_FIXTURE
        if "search/shows" in url:
            return SEARCH_FIXTURE
        if "shows/44933" in url:
            return SHOW_FIXTURE
        if "shows/999" in url:
            raise store_mod.TvGuideError("TVmaze request failed (HTTP 404): not found", reason="not_found", status=404)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod, "fetch_json", fake_fetch)
    fake_services = FakeServices(profile_home=tmp_path, settings={"request_timeout_seconds": 20})
    with TestHost(module.plugin, services=fake_services, plugin_id="tv-guide") as host:
        status = host.call_tool("tv_status", {})
        assert status["plugin"] == "tv-guide"
        sched = host.call_tool(
            "tv_schedule", {"country": "US", "date": "2027-01-02", "genre": "Drama", "limit": 5}
        )
        assert sched["count"] == 1 and sched["items"][0]["show_id"] == 42
        search = host.call_tool("tv_search", {"query": "severance", "limit": 5})
        assert search["count"] == 2
        show = host.call_tool("tv_show", {"show_id": 44933})
        assert show["next_episode"]["id"] == 2002

        with pytest.raises(ArgumentError):
            host.call_tool("tv_schedule", {"limit": "many"})

        root = host.run_command("tv", {})
        assert root.status == 0 and "Usage: eva tv" in root.text and "eva tv show" in root.text

        status_json = host.run_command("tv status", {"json": True})
        assert status_json.status == 0
        status_payload = json.loads(status_json.text)
        assert status_payload["plugin"] == "tv-guide"
        assert status_payload["request_timeout_seconds"] == 20
        status_text = host.run_command("tv status", {})
        assert status_text.status == 0 and "TVmaze" in status_text.text

        schedule_json = host.run_command(
            "tv schedule",
            {"country": "US", "date": "2027-01-02", "genre": "Drama", "limit": 5, "json": True},
        )
        assert schedule_json.status == 0
        payload = json.loads(schedule_json.text)
        assert payload["count"] == 1 and payload["items"][0]["title"] == "Example Drama"
        schedule_text = host.run_command(
            "tv schedule", {"country": "US", "date": "2027-01-02"}
        )
        assert schedule_text.status == 0 and "ABC News Live Weekend" in schedule_text.text

        search_json = host.run_command(
            "tv search", {"query": "severance", "limit": 5, "json": True}
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["results"][0]["name"] == "Severance"
        search_text = host.run_command("tv search", {"query": "severance"})
        assert search_text.status == 0 and "#44933" in search_text.text

        show_json = host.run_command("tv show", {"show_id": 44933, "json": True})
        assert show_json.status == 0
        assert json.loads(show_json.text)["next_episode"]["id"] == 2002
        show_text = host.run_command("tv show", {"show_id": 44933})
        assert show_text.status == 0 and "next: Next" in show_text.text

        failed_search = host.run_command("tv search", {"query": "   "})
        assert failed_search.status == 1 and failed_search.text.startswith("✗")
        failed_limit = host.run_command(
            "tv schedule", {"date": "2027-01-02", "limit": 99}
        )
        assert failed_limit.status == 1 and failed_limit.text.startswith("✗")
        failed_show = host.run_command("tv show", {"show_id": "abc"})
        assert failed_show.status == 1 and failed_show.text.startswith("✗")
        failed_not_found = host.run_command("tv show", {"show_id": 999})
        assert failed_not_found.status == 1 and failed_not_found.text.startswith("✗")
        assert all(call[2] == 20 for call in calls)
