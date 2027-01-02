"""Podcast Scout: Apple iTunes search, RSS episodes, Podcast Index and CLI (offline)."""
from __future__ import annotations

import gzip
import hashlib
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from podcast_scout_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"

USER_AGENT = "EvaPodcastScout/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
APPLE_TERMS = "https://performance-partners.apple.com/search-api"
PI_TOS = "https://api.podcastindex.org/tos_v2.0.html"

SEARCH_KEYS = {
    "id",
    "title",
    "artist",
    "feed_url",
    "artwork",
    "genres",
    "episode_count",
    "source",
}
EPISODE_KEYS = {
    "title",
    "published",
    "duration_seconds",
    "episode_url",
    "audio_url",
    "description_short",
}
TRENDING_KEYS = SEARCH_KEYS | {"trend_score"}


def _fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="podcast-scout",
    )


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, BaseException):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(tmp_path, *, fetcher=None, clock=None, **settings):
    store_mod = submodule("store")
    services = _services(tmp_path, **settings)
    kwargs = {"fetcher": fetcher}
    if clock is not None:
        kwargs["clock"] = clock
    return store_mod.PodcastStore(services, **kwargs)


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None):
        if raw is not None:
            self._body = raw
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _clear_pi_env(monkeypatch):
    monkeypatch.delenv("PODCASTINDEX_API_KEY", raising=False)
    monkeypatch.delenv("PODCASTINDEX_API_SECRET", raising=False)


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "podcast_episodes",
        "podcast_search",
        "podcast_status",
        "podcast_trending",
    ]
    assert all(tool.toolset == "podcast-scout" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: podcast-scout" in text
    assert "label: Podcast Scout" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in (
        "  request_timeout_seconds:",
        "  default_search_limit:",
        "  default_episodes_limit:",
        "  default_trending_limit:",
        "  podcast_index_api_key:",
        "  podcast_index_api_secret:",
    ):
        assert key in text
    assert "PODCASTINDEX_API_KEY" in text and "PODCASTINDEX_API_SECRET" in text
    # Disclosure in the manifest names hosts, terms and transport limits.
    for marker in (
        "itunes.apple.com",
        "api.podcastindex.org",
        "performance-partners.apple.com/search-api",
        "tos_v2.0.html",
        "xml.etree.ElementTree",
        "4 MiB",
        "no telemetry",
        "never",
    ):
        assert marker in text
    assert "audio" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "podcast",
        "podcast episodes",
        "podcast search",
        "podcast status",
        "podcast trending",
    ]
    # The CLI must not have needed the podcast-scout fallback root.
    assert not any(name.startswith("podcast-scout") for name in cli_names)


def test_status_reports_providers_limits_and_notes_without_network(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    call_count = []
    store = _store(
        tmp_path,
        fetcher=lambda url, headers: call_count.append(url),
        request_timeout_seconds=7,
    )
    result = store.status()
    assert call_count == []

    assert result["ok"] is True
    assert result["plugin"] == "podcast-scout"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["itunes_keyless"] is True
    assert result["podcast_index_configured"] is False
    assert result["providers"]["apple_itunes"]["configured"] is True
    assert result["providers"]["apple_itunes"]["keyless"] is True
    assert result["providers"]["podcast_index"]["configured"] is False
    assert result["providers"]["podcast_index"]["credential_source"] == "none"
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "request_timeout_seconds": 7.0,
        "default_search_limit": 10,
        "default_episodes_limit": 10,
        "default_trending_limit": 10,
    }
    assert result["limits"]["search_limit_max"] == 25
    assert result["limits"]["episodes_limit_max"] == 25
    assert result["limits"]["trending_limit_max"] == 25
    assert result["limits"]["itunes_api_limit_max"] == 50
    assert result["limits"]["response_bytes_max"] == 4 * 1024 * 1024
    assert result["limits"]["feed_bytes_max"] == 4 * 1024 * 1024
    assert result["terms_urls"]["apple_itunes_search_api"] == APPLE_TERMS
    assert result["terms_urls"]["podcast_index_tos"] == PI_TOS
    notes = " ".join(result["notes"]).lower()
    caveats = " ".join(result["caveats"]).lower()
    assert "entity=podcast" in notes and "2027-01-02" in notes
    assert "podcast index is optional" in notes
    assert "stdlib urllib" in notes and "no telemetry" in notes
    assert "private" in caveats and "never downloads audio" in caveats


def test_status_credentials_presence_never_leaks_values(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    secret_key = "KEY-should-never-appear-123"
    secret_value = "SECRET-should-never-appear-456"
    store = _store(
        tmp_path,
        podcast_index_api_key=secret_key,
        podcast_index_api_secret=secret_value,
    )
    result = store.status()
    assert result["podcast_index_configured"] is True
    pi = result["providers"]["podcast_index"]
    assert pi["configured"] is True
    assert pi["credential_source"] == "settings"
    assert pi["key_set"] is True and pi["secret_set"] is True
    dumped = json.dumps(result)
    assert secret_key not in dumped and secret_value not in dumped

    # Environment-only credentials work too.
    store = _store(tmp_path)
    monkeypatch.setenv("PODCASTINDEX_API_KEY", secret_key)
    monkeypatch.setenv("PODCASTINDEX_API_SECRET", secret_value)
    result = store.status()
    assert result["podcast_index_configured"] is True
    assert result["providers"]["podcast_index"]["credential_source"] == "env"

    # Settings win over env when both exist; mixed sources are reported.
    monkeypatch.setenv("PODCASTINDEX_API_SECRET", "env-secret")
    store = _store(tmp_path, podcast_index_api_key="setting-key")
    assert store.status()["providers"]["podcast_index"]["credential_source"] == "mixed"
    assert store.status()["podcast_index_configured"] is True

    # Only one half is a partial credential, not configured.
    monkeypatch.delenv("PODCASTINDEX_API_KEY", raising=False)
    monkeypatch.delenv("PODCASTINDEX_API_SECRET", raising=False)
    store = _store(tmp_path, podcast_index_api_key="setting-key-only")
    result = store.status()
    assert result["podcast_index_configured"] is False
    assert result["providers"]["podcast_index"]["credential_source"] == "partial"
    assert result["providers"]["podcast_index"]["key_set"] is True
    assert result["providers"]["podcast_index"]["secret_set"] is False


def test_settings_clamp_to_documented_ranges(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store = _store(
        tmp_path,
        request_timeout_seconds=999,
        default_search_limit=99,
        default_episodes_limit=0,
        default_trending_limit=5,
    )
    status = store.status()
    assert status["timeout_seconds"] == 120.0
    assert status["settings"]["default_search_limit"] == 25
    assert status["settings"]["default_episodes_limit"] == 1
    assert status["settings"]["default_trending_limit"] == 5

    store = _store(tmp_path, request_timeout_seconds=0)
    assert store.status()["timeout_seconds"] == 1.0


def test_search_apple_only_normalizes_and_requests_itunes(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher(
        {"itunes.apple.com/search": _fixture_json("itunes_search_history.json")}
    )
    store = _store(tmp_path, fetcher=fetch, default_search_limit=5)
    result = store.search("  history  ", limit=3)

    assert result["ok"] is True
    assert result["query"] == "history"
    assert result["limit"] == 3
    assert result["count"] == 3
    assert len(result["results"]) == 3
    for row in result["results"]:
        assert set(row) == SEARCH_KEYS
    first = result["results"][0]
    assert first == {
        "id": "1291579828",
        "title": "History That Doesn't Suck",
        "artist": "Prof. Greg Jackson",
        "feed_url": "https://rss.amperwave.net/v2/feed/audacynetwork/e69da14a26973f1dc761432876205254",
        "artwork": "https://is1-ssl.mzstatic.com/image/thumb/Podcasts221/v4/73/50/1f/73501fd7-de66-cdfe-d316-334eae92b855/mza_17847109988024788034.jpg/600x600bb.jpg",
        "genres": ["History", "Podcasts", "Education"],
        "episode_count": 242,
        "source": "apple",
    }
    assert result["providers"]["apple"] == {"used": True, "count": 3}
    assert result["providers"]["podcast_index"] == {
        "configured": False,
        "used": False,
        "count": 0,
    }
    assert APPLE_TERMS in result["attribution"]
    assert "Podcast Index" not in result["attribution"]
    assert any("Podcast Index is not configured" in note for note in result["notes"])
    assert result["terms_urls"] == {
        "apple_itunes_search_api": APPLE_TERMS,
        "podcast_index_tos": PI_TOS,
    }

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "itunes.apple.com"
    assert parsed.path == "/search"
    assert urllib.parse.parse_qs(parsed.query) == {
        "media": ["podcast"],
        "entity": ["podcast"],
        "term": ["history"],
        "limit": ["3"],
    }
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


def test_search_uses_default_limit_and_encodes_special_characters(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher(
        {"itunes.apple.com/search": _fixture_json("itunes_search_history.json")}
    )
    store = _store(tmp_path, fetcher=fetch, default_search_limit=5)
    result = store.search("rock & roll/?")
    assert result["limit"] == 5
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0][0]).query)
    assert query["term"] == ["rock & roll/?"]
    assert query["limit"] == ["5"]


def test_search_merges_podcast_index_and_dedupes_by_feed_url(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher(
        {
            "itunes.apple.com/search": _fixture_json("itunes_search_history.json"),
            "api.podcastindex.org/api/1.0/search/byterm": _fixture_json(
                "podcastindex_search.json"
            ),
        }
    )
    clock = lambda: 1700000000
    store = _store(
        tmp_path,
        fetcher=fetch,
        clock=clock,
        podcast_index_api_key="api-key-1",
        podcast_index_api_secret="api-secret-2",
    )
    result = store.search("history")

    assert result["count"] == 4
    assert len(calls) == 2
    apple_url, apple_headers = calls[0]
    assert _url_path(apple_url) == "/search"
    assert apple_headers["User-Agent"] == USER_AGENT
    pi_url, pi_headers = calls[1]
    assert _url_path(pi_url) == "/api/1.0/search/byterm"
    assert urllib.parse.parse_qs(urllib.parse.urlparse(pi_url).query) == {
        "q": ["history"],
        "max": ["10"],
    }
    expected_auth = hashlib.sha1(b"api-key-1api-secret-21700000000").hexdigest()
    assert pi_headers == {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "X-Auth-Key": "api-key-1",
        "X-Auth-Date": "1700000000",
        "Authorization": expected_auth,
    }

    rows = result["results"]
    assert [row["title"] for row in rows] == [
        "History That Doesn't Suck",
        "The Rest Is History",
        "Stuff You Missed in History Class",
        "Podcast Index Only Show",
    ]
    merged = rows[1]
    # Apple identity stays primary; Podcast Index matched the feed URL despite
    # the trailing slash and filled missing metadata.
    assert merged["id"] == "1537788786"
    assert merged["artist"] == "Goalhanger"
    assert merged["source"] == "apple+podcastindex"
    assert merged["episode_count"] == 1042
    pi_only = rows[3]
    assert pi_only == {
        "id": "99101",
        "title": "Podcast Index Only Show",
        "artist": "Independent Publisher",
        "feed_url": "https://feeds.example.org/index-only.rss",
        "artwork": "https://example.org/cover.png",
        "genres": ["Science", "Nature"],
        "episode_count": 17,
        "source": "podcastindex",
    }
    assert result["providers"]["apple"] == {"used": True, "count": 3}
    assert result["providers"]["podcast_index"] == {
        "configured": True,
        "used": True,
        "count": 2,
    }
    assert APPLE_TERMS in result["attribution"]
    assert "Podcast Index" in result["attribution"]
    assert result["notes"] == []


def _url_path(url: str) -> str:
    return urllib.parse.urlparse(url).path


def test_search_podcast_index_failure_is_nonfatal(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, _ = _fetcher(
        {
            "itunes.apple.com/search": _fixture_json("itunes_search_history.json"),
            "api.podcastindex.org/api/1.0/search/byterm": RuntimeError("pi down"),
        }
    )
    store = _store(
        tmp_path,
        fetcher=fetch,
        podcast_index_api_key="key",
        podcast_index_api_secret="secret",
    )
    result = store.search("history")
    assert result["count"] == 3
    assert result["providers"]["apple"] == {"used": True, "count": 3}
    assert result["providers"]["podcast_index"]["configured"] is True
    assert result["providers"]["podcast_index"]["used"] is False
    assert "error" in result["providers"]["podcast_index"]
    assert any("Podcast Index search skipped" in note for note in result["notes"])
    assert "request failed" in " ".join(result["notes"]).lower()


def test_search_apple_failure_falls_back_to_podcast_index(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, _ = _fetcher(
        {
            "itunes.apple.com/search": urllib.error.URLError("offline"),
            "api.podcastindex.org/api/1.0/search/byterm": _fixture_json(
                "podcastindex_search.json"
            ),
        }
    )
    store = _store(
        tmp_path,
        fetcher=fetch,
        podcast_index_api_key="key",
        podcast_index_api_secret="secret",
    )
    result = store.search("history")
    assert result["count"] == 2
    assert result["providers"]["apple"]["used"] is False
    assert result["providers"]["apple"]["count"] == 0
    assert "error" in result["providers"]["apple"]
    assert result["providers"]["podcast_index"]["used"] is True
    assert "Apple iTunes search failed" in " ".join(result["notes"])
    assert "Podcast Index" in result["attribution"]
    assert APPLE_TERMS not in result["attribution"]


def test_search_apple_failure_without_podcast_index_raises(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, _ = _fetcher({"itunes.apple.com/search": RuntimeError("boom")})
    store = _store(tmp_path, fetcher=fetch)
    store_mod = submodule("store")
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.search("history")
    assert excinfo.value.reason == "network"
    assert "boom" not in str(excinfo.value)


def test_search_validation_and_defensive_limits(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    called = []
    store = _store(tmp_path, fetcher=lambda url, headers: called.append(url))

    for bad in ("", "   ", None, "x" * 257):
        with pytest.raises(store_mod.PodcastError) as excinfo:
            store.search(bad)
        assert excinfo.value.reason == "invalid_query"
    assert called == []

    fetch, calls = _fetcher(
        {"itunes.apple.com/search": _fixture_json("itunes_search_history.json")}
    )
    store = _store(tmp_path, fetcher=fetch)
    # Store boundary clamps values defensively.
    assert store.search("history", limit=99)["limit"] == 25
    assert store.search("history", limit=0)["limit"] == 1
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["limit"] == ["1"]


def test_search_malformed_rows_are_skipped_and_empty_results_ok(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    payload = {
        "resultCount": 4,
        "results": [
            "not a dict",
            {"kind": "podcast"},
            {
                "collectionId": 7,
                "collectionName": "Valid Show",
                "artistName": "Host",
                "feedUrl": "https://example.com/feed.xml",
                "trackCount": "12",
            },
        ],
    }
    fetch, _ = _fetcher({"itunes.apple.com/search": payload})
    store = _store(tmp_path, fetcher=fetch)
    result = store.search("valid")
    assert result["count"] == 1
    row = result["results"][0]
    assert row["id"] == "7" and row["title"] == "Valid Show"
    assert row["episode_count"] == 12
    assert row["genres"] == []

    fetch, _ = _fetcher({"itunes.apple.com/search": {"resultCount": 0, "results": []}})
    store = _store(tmp_path, fetcher=fetch)
    empty = store.search("nothing")
    assert empty["results"] == [] and empty["count"] == 0


def test_search_bad_upstream_payloads(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    services = _services(tmp_path)
    for payload in (["no"], {"no_results": True}, {"results": "nope"}):
        fetch, _ = _fetcher({"itunes.apple.com/search": payload})
        store = store_mod.PodcastStore(services, fetcher=fetch)
        with pytest.raises(store_mod.PodcastError) as excinfo:
            store.search("history")
        assert excinfo.value.reason == "bad_upstream_response"


def test_episodes_from_feed_url_parses_sorts_and_shortens(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher({"feeds.example.com/sample.xml": _fixture_bytes("feed_sample.xml")})
    store = _store(tmp_path, fetcher=fetch)
    result = store.episodes(feed_url="  https://feeds.example.com/sample.xml  ")

    assert len(calls) == 1
    url, headers = calls[0]
    assert url == "https://feeds.example.com/sample.xml"
    assert headers["User-Agent"] == USER_AGENT
    assert "application/rss+xml" in headers["Accept"]

    assert result["ok"] is True
    assert result["feed_url"] == "https://feeds.example.com/sample.xml"
    assert result["podcast_title"] == "History & More"
    assert result["count"] == 5
    assert result["limit"] == 10
    assert result["total_items"] == 6
    assert result["skipped_items"] == 1
    assert result["resolved_via"] == "feed_url"
    assert len(result["episodes"]) == 5
    for episode in result["episodes"]:
        assert set(episode) == EPISODE_KEYS

    titles = [episode["title"] for episode in result["episodes"]]
    assert titles == [
        "Newest episode",
        "Middle episode",
        "Summary fallback episode",
        "Long description episode",
        "Undated episode",
    ]
    newest, middle, summary, long_desc, undated = result["episodes"]

    assert newest["published"] == "2026-12-31T00:05:00Z"
    assert newest["duration_seconds"] == 4718
    assert newest["episode_url"] == "https://example.com/episodes/3"
    assert newest["audio_url"] == "https://cdn.example.com/audio/3.mp3"
    assert newest["description_short"] == "Hello & welcome to the show."

    assert middle["published"] == "2026-12-28T14:15:00Z"
    assert middle["duration_seconds"] == 3723  # 01:02:03
    assert middle["episode_url"] == "http://example.com/episodes/2"
    assert middle["audio_url"] == "http://cdn.example.com/audio/2.mp3"
    assert middle["description_short"] == "Plain second episode."

    assert summary["published"] == "2026-12-20T00:00:00Z"
    assert summary["duration_seconds"] == 2730  # 45:30
    assert summary["episode_url"] is None  # javascript: link rejected
    assert summary["audio_url"] is None
    assert summary["description_short"] == "Summary fallback & more"

    assert long_desc["duration_seconds"] == 1500
    assert long_desc["description_short"].endswith("…")
    assert len(long_desc["description_short"]) <= 241
    assert "whitespace is collapsed" not in long_desc["description_short"]

    assert undated["published"] is None
    assert undated["duration_seconds"] is None
    assert undated["episode_url"] is None
    assert undated["audio_url"] is None
    assert undated["description_short"] == "Encoded fallback text"

    # Only the feed itself was fetched; audio URLs are never requested.
    assert all("cdn.example.com" not in call[0] for call in calls)


def test_episodes_limit_default_setting_and_clamping(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher({"feeds.example.com/sample.xml": _fixture_bytes("feed_sample.xml")})
    store = _store(tmp_path, fetcher=fetch, default_episodes_limit=2)
    result = store.episodes(feed_url="https://feeds.example.com/sample.xml")
    assert result["limit"] == 2
    assert result["count"] == 2
    assert [episode["title"] for episode in result["episodes"]] == [
        "Newest episode",
        "Middle episode",
    ]

    over = store.episodes(feed_url="https://feeds.example.com/sample.xml", limit=999)
    assert over["limit"] == 25
    assert over["count"] == 5  # only five titled items exist


def test_episodes_empty_feed(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, _ = _fetcher({"feeds.example.com/empty.xml": _fixture_bytes("feed_empty.xml")})
    store = _store(tmp_path, fetcher=fetch)
    result = store.episodes(feed_url="https://feeds.example.com/empty.xml")
    assert result["podcast_title"] == "Empty Cast"
    assert result["episodes"] == []
    assert result["count"] == 0
    assert result["total_items"] == 0
    assert result["skipped_items"] == 0


def test_episodes_by_podcast_id_resolves_itunes_lookup(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher(
        {
            "itunes.apple.com/lookup": _fixture_json("itunes_lookup_podcast.json"),
            "rss.amperwave.net": _fixture_bytes("feed_sample.xml"),
        }
    )
    store = _store(tmp_path, fetcher=fetch)
    result = store.episodes(podcast_id=" 1291579828 ", limit=1)
    assert result["resolved_via"] == "apple_lookup"
    assert result["feed_url"] == (
        "https://rss.amperwave.net/v2/feed/audacynetwork/e69da14a26973f1dc761432876205254"
    )
    assert result["podcast_title"] == "History & More"
    assert result["count"] == 1
    assert len(calls) == 2

    lookup_url, lookup_headers = calls[0]
    parsed = urllib.parse.urlparse(lookup_url)
    assert parsed.netloc == "itunes.apple.com" and parsed.path == "/lookup"
    assert urllib.parse.parse_qs(parsed.query) == {
        "id": ["1291579828"],
        "entity": ["podcast"],
    }
    assert lookup_headers["User-Agent"] == USER_AGENT
    assert "rss.amperwave.net" in calls[1][0]


@pytest.mark.parametrize(
    "podcast_id, reason",
    [
        ("abc", "invalid_id"),
        ("12.5", "invalid_id"),
        ("-1", "invalid_id"),
        ("", "invalid_arguments"),
        ("123456789012345678901", "invalid_id"),  # 21 digits
    ],
)
def test_episodes_invalid_podcast_id(tmp_path, monkeypatch, podcast_id, reason):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    called = []
    store = _store(tmp_path, fetcher=lambda url, headers: called.append(url))
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes(podcast_id=podcast_id)
    assert excinfo.value.reason == reason
    assert called == []


def test_episodes_requires_exactly_one_identifier(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    called = []
    store = _store(tmp_path, fetcher=lambda url, headers: called.append(url))
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes()
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes(
            feed_url="https://example.com/feed.xml", podcast_id="1291579828"
        )
    assert excinfo.value.reason == "invalid_arguments"
    assert called == []


def test_lookup_missing_or_feedless_podcast(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    services = _services(tmp_path)
    fetch, _ = _fetcher({"itunes.apple.com/lookup": {"resultCount": 0, "results": []}})
    store = store_mod.PodcastStore(services, fetcher=fetch)
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes(podcast_id="123")
    assert excinfo.value.reason == "not_found"

    no_feed = {
        "resultCount": 1,
        "results": [
            {"kind": "podcast", "collectionId": 123, "feedUrl": "ftp://bad/feed"}
        ],
    }
    fetch, _ = _fetcher({"itunes.apple.com/lookup": no_feed})
    store = store_mod.PodcastStore(services, fetcher=fetch)
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes(podcast_id="123")
    assert excinfo.value.reason == "no_feed"
    assert "no public feed_url" in str(excinfo.value)

    fetch, _ = _fetcher({"itunes.apple.com/lookup": ["not", "a", "dict"]})
    store = store_mod.PodcastStore(services, fetcher=fetch)
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes(podcast_id="123")
    assert excinfo.value.reason == "bad_upstream_response"


@pytest.mark.parametrize(
    "feed_url, reason",
    [
        ("", "invalid_arguments"),
        ("   ", "invalid_arguments"),
        ("ftp://example.com/feed.xml", "invalid_url"),
        ("file:///etc/passwd", "invalid_url"),
        ("javascript:alert(1)", "invalid_url"),
        ("//example.com/feed.xml", "invalid_url"),
        ("example.com/feed.xml", "invalid_url"),
        ("http://", "invalid_url"),
        ("https://user:pass@example.com/feed.xml", "invalid_url"),
        ("https://example.com/feed with space.xml", "invalid_url"),
        ("https://example.com/\x00feed", "invalid_url"),
        ("https://example.com/" + "a" * 2100, "invalid_url"),
    ],
)
def test_invalid_feed_urls_are_rejected_before_fetch(
    tmp_path, monkeypatch, feed_url, reason
):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    called = []
    store = _store(tmp_path, fetcher=lambda url, headers: called.append(url))
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes(feed_url=feed_url)
    assert excinfo.value.reason == reason
    assert called == []


def test_http_feed_urls_are_allowed(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher({"example.com/plain": _fixture_bytes("feed_empty.xml")})
    store = _store(tmp_path, fetcher=fetch)
    result = store.episodes(feed_url="http://example.com/plain")
    assert result["feed_url"] == "http://example.com/plain"
    assert calls[0][0] == "http://example.com/plain"


def test_episodes_feed_error_mapping(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    services = _services(tmp_path)

    def make(error):
        fetch, _ = _fetcher({"feeds.example.com": error})
        return store_mod.PodcastStore(services, fetcher=fetch)

    with pytest.raises(store_mod.PodcastError) as excinfo:
        make(store_mod.PodcastError("feed: HTTP 404", reason="http", status=404)).episodes(
            feed_url="https://feeds.example.com/a.xml"
        )
    assert excinfo.value.reason == "not_found"
    assert "404" in str(excinfo.value)

    for code in (401, 403):
        with pytest.raises(store_mod.PodcastError) as excinfo:
            make(
                store_mod.PodcastError(f"feed: HTTP {code}", reason="http", status=code)
            ).episodes(feed_url="https://feeds.example.com/a.xml")
        assert excinfo.value.reason == "http"
        assert excinfo.value.status == code
        assert "not public" in str(excinfo.value).lower()

    with pytest.raises(store_mod.PodcastError) as excinfo:
        make(store_mod.PodcastError("feed: HTTP 500", reason="http", status=500)).episodes(
            feed_url="https://feeds.example.com/a.xml"
        )
    assert excinfo.value.reason == "http" and excinfo.value.status == 500

    with pytest.raises(store_mod.PodcastError) as excinfo:
        make(RuntimeError("offline")).episodes(feed_url="https://feeds.example.com/a.xml")
    assert excinfo.value.reason == "network"

    # Feed size cap is enforced (lowered for the test).
    fetch, _ = _fetcher({"feeds.example.com": b"x" * 100})
    monkeypatch.setattr(store_mod, "MAX_FEED_BYTES", 64)
    store = store_mod.PodcastStore(services, fetcher=fetch)
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.episodes(feed_url="https://feeds.example.com/a.xml")
    assert excinfo.value.reason == "too_large"
    assert "64" in str(excinfo.value)


def test_episodes_malformed_xml_and_non_rss(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    services = _services(tmp_path)
    cases = [
        (b"<html><body>login required</body></html>", "bad_upstream_response"),
        (b'<!DOCTYPE rss [<!ENTITY x "boom">]><rss version="2.0"><channel><title>X</title></channel></rss>', "bad_upstream_response"),
        (_fixture_bytes("feed_atom.xml"), "unsupported_feed"),
        (_fixture_bytes("feed_no_channel.xml"), "bad_upstream_response"),
    ]
    for body, reason in cases:
        fetch, _ = _fetcher({"feeds.example.com": body})
        store = store_mod.PodcastStore(services, fetcher=fetch)
        with pytest.raises(store_mod.PodcastError) as excinfo:
            store.episodes(feed_url="https://feeds.example.com/a.xml")
        assert excinfo.value.reason == reason


def test_trending_requires_podcast_index_guidance(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    called = []
    store = _store(tmp_path, fetcher=lambda url, headers: called.append(url))
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.trending()
    message = str(excinfo.value)
    assert excinfo.value.reason == "missing_key"
    assert "podcast_index_api_key" in message
    assert "PODCASTINDEX_API_KEY" in message
    assert "podcast_search" in message
    assert called == []

    # Partial credentials get a clearer incomplete-credentials message.
    store = _store(tmp_path, podcast_index_api_key="only-key")
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.trending()
    assert excinfo.value.reason == "missing_key"
    assert "incomplete" in str(excinfo.value).lower()


def test_trending_normalizes_and_signs_request(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    fetch, calls = _fetcher(
        {
            "api.podcastindex.org/api/1.0/podcasts/trending": _fixture_json(
                "podcastindex_trending.json"
            )
        }
    )
    store = _store(
        tmp_path,
        fetcher=fetch,
        clock=lambda: 1700000000,
        podcast_index_api_key="api-key-1",
        podcast_index_api_secret="api-secret-2",
    )
    result = store.trending(limit=2)
    assert result["ok"] is True
    assert result["source"] == "podcastindex"
    assert result["limit"] == 2
    assert result["count"] == 2
    assert result["terms_url"] == PI_TOS
    for row in result["results"]:
        assert set(row) == TRENDING_KEYS
    first, second = result["results"]
    assert first == {
        "id": "5001",
        "title": "Trending Show",
        "artist": "Trend Author",
        "feed_url": "https://trending.example.com/feed.xml",
        "artwork": "https://trending.example.com/artwork.jpg",
        "genres": ["Tv", "Film"],
        "episode_count": None,
        "source": "podcastindex",
        "trend_score": 1,
    }
    assert second["title"] == "Second Trending Show"
    assert second["artist"] == "Author Two"
    assert second["artwork"] is None
    assert second["genres"] == ["News"]
    assert second["trend_score"] == 2

    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.netloc == "api.podcastindex.org"
    assert parsed.path == "/api/1.0/podcasts/trending"
    assert urllib.parse.parse_qs(parsed.query) == {"max": ["2"]}
    assert headers["X-Auth-Key"] == "api-key-1"
    assert headers["X-Auth-Date"] == "1700000000"
    assert headers["Authorization"] == hashlib.sha1(
        b"api-key-1api-secret-21700000000"
    ).hexdigest()
    assert headers["User-Agent"] == USER_AGENT


def test_trending_auth_and_payload_errors(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        podcast_index_api_key="super-secret-key",
        podcast_index_api_secret="super-secret-value",
    )

    fetch, _ = _fetcher(
        {
            "api.podcastindex.org": store_mod.PodcastError(
                "podcast index trending: HTTP 401", reason="http", status=401
            )
        }
    )
    store = store_mod.PodcastStore(services, fetcher=fetch)
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.trending()
    message = str(excinfo.value)
    assert excinfo.value.reason == "auth"
    assert "super-secret-key" not in message and "super-secret-value" not in message
    assert "podcast_index_api_key" in message

    for payload in (
        {"status": "false", "description": "bad things"},
        {"status": "true", "feeds": "nope"},
        ["not", "a", "dict"],
    ):
        fetch, _ = _fetcher({"api.podcastindex.org": payload})
        store = store_mod.PodcastStore(services, fetcher=fetch)
        with pytest.raises(store_mod.PodcastError) as excinfo:
            store.trending()
        assert excinfo.value.reason == "bad_upstream_response"


def test_podcast_index_search_failure_status(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    services = _services(
        tmp_path, podcast_index_api_key="k", podcast_index_api_secret="s"
    )
    fetch2, _ = _fetcher(
        {
            "itunes.apple.com/search": RuntimeError("apple down"),
            "api.podcastindex.org/api/1.0/search/byterm": {
                "status": "false",
                "description": "rate limited",
            },
        }
    )
    store = store_mod.PodcastStore(services, fetcher=fetch2)
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store.search("history")
    # Apple error wins because Podcast Index also failed; check the PI helper.
    assert excinfo.value.reason == "network"
    with pytest.raises(store_mod.PodcastError) as excinfo:
        store._podcastindex_search("history", 5, "k", "s")
    assert excinfo.value.reason == "bad_upstream_response"


def test_default_urllib_search_and_episodes_offline(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(
            {
                "url": request.full_url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
                "method": request.get_method(),
            }
        )
        if "/search" in request.full_url:
            return _FakeResponse(_fixture_json("itunes_search_history.json"))
        return _FakeResponse(raw=_fixture_bytes("feed_sample.xml"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    store = store_mod.PodcastStore(services)

    search = store.search("history", limit=2)
    assert search["count"] == 2
    assert captured[0]["url"].startswith("https://itunes.apple.com/search?")
    assert captured[0]["headers"]["user-agent"] == USER_AGENT
    assert captured[0]["headers"]["accept"] == "application/json"
    assert captured[0]["timeout"] == 7.0
    assert captured[0]["method"] == "GET"

    episodes = store.episodes(feed_url="https://feeds.example.com/sample.xml", limit=1)
    assert episodes["count"] == 1
    assert captured[1]["url"] == "https://feeds.example.com/sample.xml"
    assert captured[1]["headers"]["user-agent"] == USER_AGENT
    assert "application/rss+xml" in captured[1]["headers"]["accept"]
    assert captured[1]["timeout"] == 7.0
    assert captured[1]["method"] == "GET"


def test_default_urllib_lookup_and_trending_offline(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(
            {
                "url": request.full_url,
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        if "/lookup" in request.full_url:
            return _FakeResponse(_fixture_json("itunes_lookup_podcast.json"))
        if "/podcasts/trending" in request.full_url:
            return _FakeResponse(_fixture_json("podcastindex_trending.json"))
        return _FakeResponse(raw=_fixture_bytes("feed_sample.xml"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path,
        request_timeout_seconds=9,
        podcast_index_api_key="k1",
        podcast_index_api_secret="s1",
    )
    store = store_mod.PodcastStore(services, clock=lambda: 1700000000)

    episodes = store.episodes(podcast_id="1291579828", limit=1)
    assert episodes["resolved_via"] == "apple_lookup"
    assert episodes["count"] == 1
    assert "entity=podcast" in captured[0]["url"]
    assert captured[0]["timeout"] == 9.0

    trending = store.trending(limit=1)
    assert trending["count"] == 1
    trend_call = captured[2]
    parsed = urllib.parse.urlparse(trend_call["url"])
    assert parsed.netloc == "api.podcastindex.org"
    assert parsed.path == "/api/1.0/podcasts/trending"
    assert trend_call["headers"]["x-auth-key"] == "k1"
    assert trend_call["headers"]["x-auth-date"] == "1700000000"
    assert trend_call["headers"]["authorization"] == hashlib.sha1(
        b"k1s11700000000"
    ).hexdigest()
    assert trend_call["headers"]["user-agent"] == USER_AGENT
    assert trend_call["timeout"] == 9.0


def test_urllib_error_mapping_json(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = tools_mod.search(
        services, tools_mod.PodcastSearchParams(query="history")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http"
    assert result.details["status"] == 500
    assert "500" in result.message

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.search(
        services, tools_mod.PodcastSearchParams(query="history")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = tools_mod.search(
        services, tools_mod.PodcastSearchParams(query="history")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = tools_mod.search(
        services, tools_mod.PodcastSearchParams(query="history")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = tools_mod.search(
        services, tools_mod.PodcastSearchParams(query="history")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"
    assert "too large" in result.message.lower()


def test_urllib_gzip_json_and_feed_error_mapping(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    body = gzip.compress(
        json.dumps(_fixture_json("itunes_search_history.json")).encode("utf-8")
    )
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=body),
    )
    result = tools_mod.search(
        services, tools_mod.PodcastSearchParams(query="history", limit=1)
    )
    assert result["count"] == 1

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    raise_exc(urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None))
    result = tools_mod.episodes(
        services,
        tools_mod.PodcastEpisodesParams(feed_url="https://feeds.example.com/a.xml"),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http"
    assert "not public" in result.message.lower()

    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = tools_mod.episodes(
        services,
        tools_mod.PodcastEpisodesParams(feed_url="https://feeds.example.com/a.xml"),
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.episodes(
        services,
        tools_mod.PodcastEpisodesParams(feed_url="https://feeds.example.com/a.xml"),
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "network"


def test_tool_schema_strictness_and_toolerror_paths(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        if "/search" in request.full_url:
            return _FakeResponse(_fixture_json("itunes_search_history.json"))
        if "/lookup" in request.full_url:
            return _FakeResponse(_fixture_json("itunes_lookup_podcast.json"))
        return _FakeResponse(raw=_fixture_bytes("feed_sample.xml"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        status = host.call_tool("podcast_status", {})
        assert status["ok"] is True and status["itunes_keyless"] is True
        assert status["podcast_index_configured"] is False

        search = host.call_tool("podcast_search", {"query": "history", "limit": 2})
        assert search["count"] == 2
        assert all(set(row) == SEARCH_KEYS for row in search["results"])

        empty_query = host.call_tool("podcast_search", {"query": "   "})
        assert isinstance(empty_query, ToolError)
        assert empty_query.details["reason"] == "invalid_query"

        bad_feed = host.call_tool(
            "podcast_episodes", {"feed_url": "ftp://example.com/feed.xml"}
        )
        assert isinstance(bad_feed, ToolError)
        assert bad_feed.details["reason"] == "invalid_url"

        missing_id = host.call_tool("podcast_episodes", {})
        assert isinstance(missing_id, ToolError)
        assert missing_id.details["reason"] == "invalid_arguments"

        # Numeric JSON ids are accepted as well as strings.
        by_id = host.call_tool(
            "podcast_episodes", {"podcast_id": 1291579828, "limit": 1}
        )
        assert by_id["resolved_via"] == "apple_lookup"
        assert by_id["count"] == 1

        trending = host.call_tool("podcast_trending", {})
        assert isinstance(trending, ToolError)
        assert trending.details["reason"] == "missing_key"
        assert "podcast_index_api_key" in trending.message

        with pytest.raises(ArgumentError):
            host.call_tool("podcast_search", {})
        with pytest.raises(ArgumentError):
            host.call_tool("podcast_search", {"query": "history", "limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("podcast_search", {"query": "history", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("podcast_search", {"query": "history", "extra": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("podcast_search", {"query": 42})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "podcast_episodes",
                {"feed_url": "https://example.com/f.xml", "limit": 26},
            )
        with pytest.raises(ArgumentError):
            host.call_tool("podcast_episodes", {"feed_url": "https://example.com/f.xml", "extra": 1})


def test_cli_offline_surface(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "itunes.apple.com/search" in url:
            return _FakeResponse(_fixture_json("itunes_search_history.json"))
        if "/search/byterm" in url:
            return _FakeResponse(_fixture_json("podcastindex_search.json"))
        if "/podcasts/trending" in url:
            return _FakeResponse(_fixture_json("podcastindex_trending.json"))
        if "itunes.apple.com/lookup" in url:
            return _FakeResponse(_fixture_json("itunes_lookup_podcast.json"))
        return _FakeResponse(raw=_fixture_bytes("feed_sample.xml"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(
        tmp_path,
        podcast_index_api_key="cli-key",
        podcast_index_api_secret="cli-secret",
    )
    with host:
        root = host.run_command("podcast")
        assert root.status == 0
        assert "eva podcast search QUERY" in root.text

        status_text = host.run_command("podcast status")
        assert status_text.status == 0
        assert "Apple iTunes keyless" in status_text.text
        assert "Podcast Index configured" in status_text.text
        assert APPLE_TERMS in status_text.text

        status_json = host.run_command("podcast status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["podcast_index_configured"] is True
        assert payload["timeout_seconds"] == 15.0

        search_json = host.run_command(
            "podcast search", ["history", "--limit", "2", "--json"]
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["count"] == 2
        assert search["limit"] == 2
        assert search["providers"]["podcast_index"]["used"] is True
        assert APPLE_TERMS in search["attribution"]
        assert "Podcast Index" in search["attribution"]

        search_text = host.run_command("podcast search", ["history", "--limit", "1"])
        assert search_text.status == 0
        assert "Podcast Scout: 1 result(s)" in search_text.text
        assert "History That Doesn't Suck" in search_text.text
        assert "feed: https://rss.amperwave.net/" in search_text.text

        ep_json = host.run_command(
            "podcast episodes",
            ["https://feeds.example.com/sample.xml", "--limit", "2", "--json"],
        )
        assert ep_json.status == 0
        episodes = json.loads(ep_json.text)
        assert episodes["podcast_title"] == "History & More"
        assert episodes["count"] == 2
        assert episodes["resolved_via"] == "feed_url"

        ep_text = host.run_command(
            "podcast episodes", ["https://feeds.example.com/sample.xml", "--limit", "1"]
        )
        assert ep_text.status == 0
        assert "History & More" in ep_text.text
        assert "Newest episode" in ep_text.text
        assert "1:18:38" in ep_text.text  # 4718 seconds formatted

        ep_id = host.run_command(
            "podcast episodes", ["--id", "1291579828", "--limit", "1", "--json"]
        )
        assert ep_id.status == 0
        by_id = json.loads(ep_id.text)
        assert by_id["resolved_via"] == "apple_lookup"
        assert "rss.amperwave.net" in by_id["feed_url"]

        trend_json = host.run_command(
            "podcast trending", ["--limit", "1", "--json"]
        )
        assert trend_json.status == 0
        trending = json.loads(trend_json.text)
        assert trending["count"] == 1
        assert trending["results"][0]["title"] == "Trending Show"
        assert trending["results"][0]["trend_score"] == 1

        trend_text = host.run_command("podcast trending", ["--limit", "1"])
        assert trend_text.status == 0
        assert "Trending Show" in trend_text.text
        assert "trend #1" in trend_text.text

        bad_search = host.run_command("podcast search", ["   "])
        assert bad_search.status == 1
        assert bad_search.text.startswith("✗")

        bad_feed = host.run_command(
            "podcast episodes", ["ftp://example.com/feed.xml"]
        )
        assert bad_feed.status == 1
        assert bad_feed.text.startswith("✗")

        no_id = host.run_command("podcast episodes")
        assert no_id.status == 1
        assert no_id.text.startswith("✗")

    # Without Podcast Index credentials, trending exits 1 with guidance.
    host = _host(tmp_path)
    with host:
        missing = host.run_command("podcast trending")
        assert missing.status == 1
        assert missing.text.startswith("✗")
        assert "podcast_index_api_key" in missing.text

        search_no_pi = host.run_command("podcast search", ["history", "--json"])
        assert search_no_pi.status == 0
        payload = json.loads(search_no_pi.text)
        assert payload["providers"]["podcast_index"]["configured"] is False
        assert any("not configured" in note for note in payload["notes"])


def test_cli_network_error_is_clean_failure(tmp_path, monkeypatch):
    _clear_pi_env(monkeypatch)
    store_mod = submodule("store")

    def offline(request, timeout=None):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
    host = _host(tmp_path)
    with host:
        failed = host.run_command("podcast search", ["history"])
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "network" in failed.text.lower()

        failed_status = host.run_command("podcast status", ["--json"])
        assert failed_status.status == 0
        assert json.loads(failed_status.text)["ok"] is True


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for marker in (
        "podcast_status",
        "podcast_search",
        "podcast_episodes",
        "podcast_trending",
        "itunes.apple.com",
        "api.podcastindex.org",
        "2027-01-02",
        "4 MiB",
        "https://performance-partners.apple.com/search-api",
        "https://api.podcastindex.org/tos_v2.0.html",
        "xml.etree.ElementTree",
        "never downloaded",
    ):
        assert marker in readme
    names = {p.name for p in ROOT.iterdir()}
    assert "LICENSE" in names
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
    assert ".gitignore" in names
