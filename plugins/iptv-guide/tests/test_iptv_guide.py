"""IPTV Guide tests: M3U parsing, cache/TTL, tools and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, FakeSettings, TestHost
from hermes_sdk.tools import ArgumentError

from iptv_guide_test_support import ROOT, load_package, submodule

# ── fixtures ──────────────────────────────────────────────────────────────────

COUNTRIES_FIXTURE = [
    {"name": "Canada", "code": "CA", "languages": ["eng", "fra"], "flag": "🇨🇦"},
    {"name": "Germany", "code": "DE", "languages": ["deu"], "flag": "🇩🇪"},
    {"name": "United Kingdom", "code": "UK", "languages": ["eng"], "flag": "🇬🇧"},
    {"name": "United States", "code": "US", "languages": ["eng", "spa"], "flag": "🇺🇸"},
]

CATEGORIES_FIXTURE = [
    {"id": "documentary", "name": "Documentary", "description": "Documentary programming"},
    {"id": "general", "name": "General", "description": "General programming"},
    {"id": "kids", "name": "Kids", "description": "Children's programming"},
    {"id": "movies", "name": "Movies", "description": "Movies"},
    {"id": "music", "name": "Music", "description": "Music"},
    {"id": "news", "name": "News", "description": "News"},
    {"id": "sports", "name": "Sports", "description": "Sports"},
    {"id": "xxx", "name": "XXX", "description": "Adult"},
]

US_PLAYLIST = (
    '\ufeff#EXTM3U x-tvg-url="https://epg.example/guide.xml"\r\n'
    '#EXTINF:-1 tvg-id="CBCNews.us@SD" tvg-logo="https://img.example/cbc.png" group-title="News",CBC News (720p)\r\n'
    "https://stream.example/cbc.m3u8\r\n"
    '#EXTINF:-1 tvg-id="ESPN.us@HD" tvg-logo="https://img.example/espn.png" group-title="Sports",ESPN (1080p) [Geo-blocked]\r\n'
    "https://stream.example/espn.m3u8\r\n"
    '#EXTINF:-1 tvg-id="Fox.us@SD" tvg-logo="" group-title="General;News",Fox (480p) [Not 24/7]\r\n'
    "http://stream.example/fox-sd.m3u8\r\n"
    '#EXTINF:-1 tvg-id="Fox.us@East" tvg-logo="https://img.example/fox.png" '
    'http-user-agent="EvaTestUA/1.0" http-referrer="https://ref.example/" group-title="General",Fox (1080p)\r\n'
    "#EXTVLCOPT:http-user-agent=EvaTestUA/1.0\r\n"
    "#EXTVLCOPT:http-referrer=https://ref.example/\r\n"
    "https://stream.example/fox-east.m3u8\r\n"
    '#EXTINF:-1 tvg-id="HeaderTV.us@SD" tvg-logo="javascript:alert(1)" group-title="News",Header TV (720p)\r\n'
    "#EXTVLCOPT:http-user-agent=HeaderUA/2.0\r\n"
    "https://stream.example/header.m3u8\r\n"
    '#EXTINF:-1 tvg-id="KidsOne.us@SD" tvg-logo="https://img.example/kids.png" group-title="Kids;Animation",Kids One (720p)\r\n'
    "https://stream.example/kids.m3u8\r\n"
    '#EXTINF:-1 tvg-id="Docs.us@SD" tvg-logo="https://img.example/docs.png" group-title="Documentary",Docs TV (1080p)\r\n'
    "https://stream.example/docs.m3u8\r\n"
    '#EXTINF:-1 tvg-id="MusicOne.us@SD" tvg-logo="https://img.example/music.png" group-title="Music",Music One (1080p)\r\n'
    "https://stream.example/music.m3u8\r\n"
    '#EXTINF:-1 tvg-id="RT.us@SD" tvg-logo="https://img.example/rt.png" group-title="News",RT (1080p)\r\n'
    "rtmp://stream.example/rt/live\r\n"
    '#EXTINF:-1 tvg-id="NoUrl.us@SD" tvg-logo="https://img.example/nourl.png" group-title="News",No URL TV\r\n'
    '#EXTINF:-1 tvg-id="AdultOne.us@SD" tvg-logo="https://img.example/adult.png" group-title="xxx",Adult One (720p)\r\n'
    "https://stream.example/adult.m3u8\r\n"
)

CA_PLAYLIST = (
    "#EXTM3U\r\n"
    '#EXTINF:-1 tvg-id="CBCNews.ca@SD" tvg-logo="https://img.example/cbc-ca.png" group-title="News",CBC News (1080p)\r\n'
    "https://stream.example/cbc-ca.m3u8\r\n"
    '#EXTINF:-1 tvg-id="RadioCanada.ca@SD" tvg-logo="https://img.example/rc.png" group-title="General",Radio-Canada (720p)\r\n'
    "https://stream.example/rc.m3u8\r\n"
    '#EXTINF:-1 tvg-id="Fox.us@CA" tvg-logo="https://img.example/fox-ca.png" group-title="General",Fox (720p)\r\n'
    "https://stream.example/fox-ca.m3u8\r\n"
)

UK_PLAYLIST = (
    "#EXTM3U\r\n"
    '#EXTINF:-1 tvg-id="BBCNews.uk@SD" tvg-logo="https://img.example/bbc.png" group-title="News",BBC News (720p)\r\n'
    "https://stream.example/bbc.m3u8\r\n"
    '#EXTINF:-1 tvg-id="BBCNews.uk@HD" tvg-logo="https://img.example/bbc-hd.png" group-title="News",BBC News (1080p)\r\n'
    "https://stream.example/bbc-hd.m3u8\r\n"
    '#EXTINF:-1 tvg-id="BBCOne.uk@SD" tvg-logo="https://img.example/bbc1.png" group-title="General",BBC One (1080p) [Geo-blocked]\r\n'
    "https://stream.example/bbc1.m3u8\r\n"
)

EXTRA_GLOBAL = (
    '\r\n#EXTINF:-1 tvg-id="ARD.de@SD" tvg-logo="https://img.example/ard.png" group-title="News",ARD (720p)\r\n'
    "https://stream.example/ard.m3u8\r\n"
    '#EXTINF:-1 tvg-logo="https://img.example/mystery.png" group-title="News",Mystery TV (360p)\r\n'
    "https://stream.example/mystery.m3u8\r\n"
)

GLOBAL_PLAYLIST = US_PLAYLIST + EXTRA_GLOBAL + CA_PLAYLIST + UK_PLAYLIST

GLOBAL_ENTRIES = 17
GLOBAL_SKIPPED = 2
US_ENTRIES = 9
US_SKIPPED = 2


class FakeClock:
    def __init__(self, start: float = 1_798_898_400.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeFetcher:
    """Offline replacement for store.fetch_url: routes maps exact URL to bytes/text/exc."""

    def __init__(self, routes: dict | None = None) -> None:
        self.routes = dict(routes or {})
        self.calls: list[dict] = []
        self.error: BaseException | None = None

    def __call__(self, url: str, timeout: float = 20.0):
        self.calls.append({"url": url, "timeout": timeout})
        if self.error is not None:
            raise self.error
        if url not in self.routes:
            raise AssertionError(f"unexpected request: {url}")
        payload = self.routes[url]
        if isinstance(payload, BaseException):
            raise payload
        return payload


def _routes(store, **extra):
    routes = {
        store.COUNTRIES_URL: json.dumps(COUNTRIES_FIXTURE).encode("utf-8"),
        store.CATEGORIES_URL: json.dumps(CATEGORIES_FIXTURE).encode("utf-8"),
        store.GLOBAL_PLAYLIST_URL: GLOBAL_PLAYLIST.encode("utf-8"),
        store.COUNTRY_PLAYLIST_URL.format(code="us"): US_PLAYLIST.encode("utf-8"),
        store.COUNTRY_PLAYLIST_URL.format(code="ca"): CA_PLAYLIST.encode("utf-8"),
        store.COUNTRY_PLAYLIST_URL.format(code="uk"): UK_PLAYLIST.encode("utf-8"),
    }
    routes.update(extra)
    return routes


def _services(tmp_path, settings=None):
    return SimpleNamespace(
        data_dir=tmp_path / "data", settings=FakeSettings(dict(settings or {}))
    )


def _store(tmp_path, *, settings=None, fetcher=None, clock=None):
    store = submodule("store")
    return store.GuideStore(
        _services(tmp_path, settings),
        fetcher=fetcher if fetcher is not None else FakeFetcher(_routes(store)),
        clock=clock or FakeClock(),
    )


def _de_404(store):
    url = store.COUNTRY_PLAYLIST_URL.format(code="de")
    return {url: urllib.error.HTTPError(url, 404, "Not Found", {}, None)}


# ── manifest, declarations and CLI registration ───────────────────────────────


def test_manifest_declares_tools_and_required_fields():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "iptv_channel",
        "iptv_countries",
        "iptv_search",
        "iptv_status",
        "iptv_streams",
    ]
    for tool in module.plugin.tools:
        assert tool.toolset == "iptv-guide"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for needle in (
        "name: iptv-guide",
        "label: IPTV Guide",
        "kind: standalone",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/iptv-guide",
        "manifest_version: 2",
        'requires_hermes: ">=1.1.0"',
        "provides_hooks: []",
        "provides_middleware: []",
        "cache_ttl_hours:",
        "request_timeout_seconds:",
        "max_results:",
        "include_adult:",
    ):
        assert needle in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names
    assert "default: 24" in text
    assert "IPTV-org" in text and "never fetches" in text
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert "__pycache__/" in (ROOT / ".gitignore").read_text(encoding="utf-8")


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert {
        "iptv",
        "iptv status",
        "iptv search",
        "iptv countries",
        "iptv channel",
        "iptv streams",
    } <= cli_names


# ── M3U parsing ───────────────────────────────────────────────────────────────


def test_parse_m3u_normalizes_entries_flags_quality_and_headers():
    store = submodule("store")
    entries, skipped = store.parse_m3u(US_PLAYLIST, default_country="US")
    assert skipped == US_SKIPPED
    assert len(entries) == US_ENTRIES
    by_id: dict[str, list[dict]] = {}
    for entry in entries:
        by_id.setdefault(entry["channel_id"], []).append(entry)

    cbc = by_id["CBCNews.us"][0]
    assert cbc["name"] == "CBC News"
    assert cbc["quality"] == "720p"
    assert cbc["labels"] == []
    assert cbc["categories"] == ["news"]
    assert cbc["country"] == "US"
    assert cbc["feed"] == "SD"
    assert cbc["stream_url"] == "https://stream.example/cbc.m3u8"
    assert cbc["logo"] == "https://img.example/cbc.png"

    espn = by_id["ESPN.us"][0]
    assert espn["name"] == "ESPN"
    assert espn["quality"] == "1080p"
    assert espn["labels"] == ["Geo-blocked"]

    fox = by_id["Fox.us"]
    assert len(fox) == 2
    sd = [entry for entry in fox if entry["feed"] == "SD"][0]
    assert sd["name"] == "Fox"
    assert sd["quality"] == "480p"
    assert sd["labels"] == ["Not 24/7"]
    assert sd["categories"] == ["general", "news"]
    assert sd["stream_url"] == "http://stream.example/fox-sd.m3u8"
    assert "logo" not in sd
    assert "http_user_agent" not in sd

    east = [entry for entry in fox if entry["feed"] == "East"][0]
    assert east["quality"] == "1080p"
    assert east["http_user_agent"] == "EvaTestUA/1.0"
    assert east["http_referrer"] == "https://ref.example/"
    assert east["logo"] == "https://img.example/fox.png"

    header = by_id["HeaderTV.us"][0]
    assert "logo" not in header  # javascript: logo rejected
    assert header["http_user_agent"] == "HeaderUA/2.0"  # from #EXTVLCOPT

    kids = by_id["KidsOne.us"][0]
    assert kids["categories"] == ["kids", "animation"]
    assert kids["labels"] == []

    assert by_id["AdultOne.us"][0]["categories"] == ["xxx"]
    assert "RT.us" not in by_id  # rtmp:// skipped
    assert "NoUrl.us" not in by_id  # missing URL skipped
    assert all(entry["stream_url"].startswith(("http://", "https://")) for entry in entries)


def test_parse_m3u_edge_cases():
    store = submodule("store")
    text = (
        "#EXTM3U\n"
        "https://stray.example/before-any-entry.m3u8\n"
        '#EXTINF:-1 tvg-logo="https://img.example/x.png" group-title="Undefined;News;news",Mystery (540p) [Geo-blocked;Not 24/7]\n'
        "https://s.example/a.m3u8\n"
        '#EXTINF:-1 tvg-id="Bad ID!@SD" group-title="",Bad (720p)\n'
        "https://s.example/b.m3u8\n"
        '#EXTINF:-1 tvg-id="NoComma.us" tvg-logo="javascript:bad" group-title="Movies"\n'
        "https://s.example/c.m3u8\n"
        "#EXTVLCOPT:http-user-agent=UA/1\n"
        '#EXTINF:-1 tvg-id="Tail.us@SD" group-title="News",Tail\n'
    )
    entries, skipped = store.parse_m3u(text, default_country="DE")
    assert skipped == 1  # Tail has no URL
    assert len(entries) == 3
    mystery, bad, nocomma = entries
    assert mystery["name"] == "Mystery"
    assert mystery["quality"] == "540p"
    assert mystery["labels"] == ["Geo-blocked", "Not 24/7"]
    assert mystery["categories"] == ["news"]
    assert mystery["channel_id"] is None and mystery["tvg_id"] is None
    assert mystery["country"] == "DE"  # playlist default
    assert bad["channel_id"] is None  # invalid tvg-id rejected
    assert bad["name"] == "Bad" and bad["quality"] == "720p"
    assert nocomma["channel_id"] == "NoComma.us"
    assert nocomma["name"] == "NoComma.us"  # no display name -> channel id
    assert "logo" not in nocomma
    assert entries[0]["country"] == "DE"
    assert store.parse_m3u("") == ([], 0)
    assert store.parse_m3u("#EXTM3U\n") == ([], 0)
    with pytest.raises(store.GuideError):
        store.parse_m3u(None)  # type: ignore[arg-type]


def test_parse_m3u_without_default_country_uses_id_suffix():
    store = submodule("store")
    entries, skipped = store.parse_m3u(GLOBAL_PLAYLIST)
    assert skipped == GLOBAL_SKIPPED
    assert len(entries) == GLOBAL_ENTRIES
    by_tvg = {entry["tvg_id"]: entry for entry in entries}
    assert by_tvg["BBCNews.uk@HD"]["country"] == "UK"
    assert by_tvg["Fox.us@CA"]["country"] == "US"  # id suffix, not feed
    mystery = [entry for entry in entries if entry["name"] == "Mystery TV"][0]
    assert mystery["channel_id"] is None and mystery["country"] is None
    assert mystery["labels"] == []


# ── production HTTP path (monkeypatched urlopen) ──────────────────────────────


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status
        self.read_n: int | None = None

    def read(self, n: int = -1) -> bytes:
        self.read_n = n
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_url_sends_headers_timeout_and_bounds_read(monkeypatch):
    store = submodule("store")
    seen: dict = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        seen["timeout"] = timeout
        seen["method"] = request.get_method()
        response = FakeResponse(b"#EXTM3U\n")
        seen["response"] = response
        return response

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    body = store.fetch_url(store.COUNTRIES_URL, timeout=12.5)
    assert body == b"#EXTM3U\n"
    assert seen["url"] == "https://iptv-org.github.io/api/countries.json"
    assert seen["headers"]["user-agent"] == store.USER_AGENT
    assert "application/json" in seen["headers"]["accept"]
    assert seen["timeout"] == 12.5
    assert seen["method"] == "GET"
    assert seen["response"].read_n == store.MAX_BODY_BYTES + 1


def test_fetch_url_rejects_foreign_origins_without_network(monkeypatch):
    store = submodule("store")
    calls = []

    def fail_urlopen(*args, **kwargs):
        calls.append(1)
        raise AssertionError("network should not be touched")

    monkeypatch.setattr(urllib.request, "urlopen", fail_urlopen)
    for url in (
        "https://example.com/countries.json",
        "http://iptv-org.github.io/api/countries.json",
        "https://iptv-org.github.io.evil.test/api/countries.json",
    ):
        with pytest.raises(store.GuideError) as info:
            store.fetch_url(url)
        assert info.value.reason == "blocked_url"
    assert calls == []


def test_fetch_url_maps_http_network_and_size_errors(monkeypatch):
    store = submodule("store")

    def http_error(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", http_error)
    with pytest.raises(store.GuideError) as info:
        store.fetch_url(store.COUNTRIES_URL)
    assert info.value.reason == "http_error" and info.value.status == 503

    def url_error(request, timeout=0):
        raise urllib.error.URLError("dns down")

    monkeypatch.setattr(urllib.request, "urlopen", url_error)
    with pytest.raises(store.GuideError) as info:
        store.fetch_url(store.COUNTRIES_URL)
    assert info.value.reason == "network_error"

    def timeout_error(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", timeout_error)
    with pytest.raises(store.GuideError) as info:
        store.fetch_url(store.COUNTRIES_URL)
    assert info.value.reason == "network_error"

    def status_204(request, timeout=0):
        return FakeResponse(b"", status=204)

    monkeypatch.setattr(urllib.request, "urlopen", status_204)
    with pytest.raises(store.GuideError) as info:
        store.fetch_url(store.COUNTRIES_URL)
    assert info.value.reason == "http_error" and info.value.status == 204

    def huge(request, timeout=0):
        return FakeResponse(b"x" * 20)

    monkeypatch.setattr(urllib.request, "urlopen", huge)
    with pytest.raises(store.GuideError) as info:
        store.fetch_url(store.COUNTRIES_URL, max_bytes=10)
    assert info.value.reason == "response_too_large"


# ── metadata, cache and TTL ───────────────────────────────────────────────────


def test_countries_sorted_limited_and_metadata_cached(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    clock = FakeClock()
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=clock)

    result = guide.countries()
    assert result["ok"] is True
    assert result["total"] == 4 and result["returned"] == 4 and result["truncated"] is False
    assert [row["name"] for row in result["countries"]] == [
        "Canada",
        "Germany",
        "United Kingdom",
        "United States",
    ]
    canada = result["countries"][0]
    assert canada["code"] == "CA"
    assert canada["flag"] == "🇨🇦"
    assert canada["languages"] == ["eng", "fra"]
    assert canada["playlist_url"] == "https://iptv-org.github.io/iptv/countries/ca.m3u"
    assert canada["cached"] is False and canada["channel_count"] is None
    assert canada["playlist_not_found"] is False
    assert result["cache"]["state"] == "refetched"
    assert result["cache"]["fetched_at"] == "2027-01-02T14:00:00Z"
    assert [call["url"] for call in fetcher.calls] == [
        store_mod.COUNTRIES_URL,
        store_mod.CATEGORIES_URL,
    ]
    assert all(call["timeout"] == 20.0 for call in fetcher.calls)
    assert (tmp_path / "data" / "meta.json").exists()
    manifest = json.loads((tmp_path / "data" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["meta"]["countries"] == 4 and manifest["meta"]["categories"] == 8

    second = guide.countries()
    assert second["cache"]["state"] == "hit"
    assert len(fetcher.calls) == 2  # no refetch while fresh

    limited = guide.countries(limit=2)
    assert limited["returned"] == 2 and limited["truncated"] is True and limited["limit"] == 2
    assert [row["code"] for row in limited["countries"]] == ["CA", "DE"]

    clamped = guide.countries(limit=999)
    assert clamped["limit"] == 250 and clamped["returned"] == 4
    assert guide.countries(limit=0)["limit"] == 1

    clock.advance(24 * 3600 + 1)
    expired = guide.countries()
    assert expired["cache"]["state"] == "refetched"
    assert len(fetcher.calls) == 4


def test_country_search_uses_country_playlist_cache_and_ttl(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    clock = FakeClock()
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=clock)

    result = guide.search(country="US", query="cbc")
    assert result["scope"] == "country" and result["country"] == "US"
    assert result["matched"] == 1 and result["returned"] == 1 and result["truncated"] is False
    row = result["results"][0]
    assert row == {
        "channel_id": "CBCNews.us",
        "name": "CBC News",
        "country": "US",
        "country_name": "United States",
        "category": "news",
        "categories": ["news"],
        "language": None,
        "logo": "https://img.example/cbc.png",
        "stream_url": "https://stream.example/cbc.m3u8",
        "quality": "720p",
        "feed": "SD",
        "source": "IPTV-org",
        "source_notes": [],
        "stream_count": 1,
    }
    assert result["cache"]["state"] == "refetched"
    assert result["cache"]["scope"] == "US"
    urls = [call["url"] for call in fetcher.calls]
    assert store_mod.COUNTRY_PLAYLIST_URL.format(code="us") in urls
    assert store_mod.GLOBAL_PLAYLIST_URL not in urls
    assert (tmp_path / "data" / "playlists" / "US.json").exists()
    assert not (tmp_path / "data" / "global.json").exists()
    cached = json.loads((tmp_path / "data" / "playlists" / "US.json").read_text(encoding="utf-8"))
    assert cached["entry_count"] == US_ENTRIES and cached["skipped"] == US_SKIPPED
    assert cached["not_found"] is False and cached["country"] == "US"

    calls_before = len(fetcher.calls)
    second = guide.search(country="US", query="cbc")
    assert second["cache"]["state"] == "hit"
    assert len(fetcher.calls) == calls_before

    countries = guide.countries()
    us_row = [row for row in countries["countries"] if row["code"] == "US"][0]
    assert us_row["cached"] is True
    assert us_row["channel_count"] == US_ENTRIES
    assert us_row["playlist_not_found"] is False
    assert us_row["cache_age_hours"] == 0.0

    clock.advance(24 * 3600 + 1)
    refreshed = guide.search(country="US", query="cbc")
    assert refreshed["cache"]["state"] == "refetched"
    assert len(fetcher.calls) == calls_before + 3  # metadata (2) + US playlist (1)


def test_global_search_fetches_index_once(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=FakeClock())

    result = guide.search(query="bbc news")
    assert result["scope"] == "global" and result["country"] is None
    assert result["matched"] == 1 and result["streams_matched"] == 2
    row = result["results"][0]
    assert row["channel_id"] == "BBCNews.uk"
    assert row["name"] == "BBC News"
    assert row["country"] == "UK" and row["country_name"] == "United Kingdom"
    assert row["stream_url"] == "https://stream.example/bbc.m3u8"
    assert row["quality"] == "720p" and row["feed"] == "SD"
    assert row["stream_count"] == 2
    urls = [call["url"] for call in fetcher.calls]
    assert store_mod.GLOBAL_PLAYLIST_URL in urls
    assert not any("/countries/" in url for url in urls)
    global_cache = json.loads((tmp_path / "data" / "global.json").read_text(encoding="utf-8"))
    assert global_cache["entry_count"] == GLOBAL_ENTRIES
    assert global_cache["skipped"] == GLOBAL_SKIPPED
    assert global_cache["scope"] == "GLOBAL"
    manifest = json.loads((tmp_path / "data" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["global"]["entries"] == GLOBAL_ENTRIES

    calls_before = len(fetcher.calls)
    again = guide.search(query="bbc news")
    assert again["cache"]["state"] == "hit"
    assert len(fetcher.calls) == calls_before

    # global cbc search groups the US and CA channels separately
    cbc = guide.search(query="cbc")
    assert cbc["matched"] == 2
    assert {row["channel_id"] for row in cbc["results"]} == {"CBCNews.us", "CBCNews.ca"}

    mystery = guide.search(query="mystery")
    assert mystery["matched"] == 1
    mrow = mystery["results"][0]
    assert mrow["channel_id"] is None and mrow["name"] == "Mystery TV"
    assert mrow["country"] is None and mrow["country_name"] is None
    assert mrow["quality"] == "360p"


def test_gb_alias_and_country_validation(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=FakeClock())
    result = guide.search(country="gb", query="bbc")
    assert result["country"] == "UK" and result["scope"] == "country"
    assert result["results"][0]["country"] == "UK"
    urls = [call["url"] for call in fetcher.calls]
    assert store_mod.COUNTRY_PLAYLIST_URL.format(code="uk") in urls

    for bad in ("ZZ", "U1", "USA", "12", "U$"):
        with pytest.raises(store_mod.GuideError) as info:
            guide.search(country=bad, query="x")
        assert info.value.reason == "invalid_country"
        assert "GB is accepted" in str(info.value) or "Unknown country" in str(info.value)

    with pytest.raises(store_mod.GuideError) as info:
        guide.search(country="", category="")
    assert info.value.reason == "invalid_query"


def test_refresh_flag_stale_fallback_and_no_cache_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    clock = FakeClock()
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=clock)

    first = guide.search(country="US", query="fox")
    assert first["cache"]["state"] == "refetched"
    calls = len(fetcher.calls)
    forced = guide.search(country="US", query="fox", refresh=True)
    assert forced["cache"]["state"] == "refetched"
    assert len(fetcher.calls) == calls + 3  # metadata refreshed too
    assert forced["matched"] == 1 and forced["results"][0]["stream_count"] == 2

    clock.advance(25 * 3600)
    fetcher.error = urllib.error.URLError("offline")
    stale = guide.search(country="US", query="fox")
    assert stale["ok"] is True
    assert stale["cache"]["state"] == "stale_fallback"
    assert stale["cache"]["stale_fallback"] is True
    assert "offline" in stale["cache"]["warning"]
    assert stale["matched"] == 1
    assert any("Refresh failed" in note for note in stale["notes"])

    stale_countries = guide.countries()
    assert stale_countries["cache"]["state"] == "stale_fallback"
    assert stale_countries["total"] == 4

    # no cache at all: network failures become ToolErrors through handlers
    empty_fetcher = FakeFetcher({})
    empty_fetcher.error = urllib.error.URLError("offline")
    empty_guide = store_mod.GuideStore(
        _services(tmp_path / "empty"), fetcher=empty_fetcher, clock=FakeClock()
    )
    with pytest.raises(store_mod.GuideError) as info:
        empty_guide.search(country="US", query="cbc")
    assert info.value.reason == "network_error"
    assert "offline" in str(info.value)

    # invalid metadata JSON
    bad_meta = FakeFetcher(
        {
            store_mod.COUNTRIES_URL: b"<html>not json</html>",
            store_mod.CATEGORIES_URL: b"[]",
        }
    )
    bad_guide = store_mod.GuideStore(
        _services(tmp_path / "badmeta"), fetcher=bad_meta, clock=FakeClock()
    )
    with pytest.raises(store_mod.GuideError) as info:
        bad_guide.search(country="US", query="cbc")
    assert info.value.reason == "invalid_response"

    # 200 response with an HTML body instead of an M3U playlist
    routes = _routes(store_mod)
    routes[store_mod.COUNTRY_PLAYLIST_URL.format(code="us")] = b"<html>blocked</html>"
    html_guide = store_mod.GuideStore(
        _services(tmp_path / "html"), fetcher=FakeFetcher(routes), clock=FakeClock()
    )
    with pytest.raises(store_mod.GuideError) as info:
        html_guide.search(country="US", query="cbc")
    assert info.value.reason == "invalid_response"

    # response too large from a fetcher
    oversized = FakeFetcher({store_mod.COUNTRIES_URL: b"x" * (store_mod.MAX_BODY_BYTES + 1)})
    big_guide = store_mod.GuideStore(
        _services(tmp_path / "big"), fetcher=oversized, clock=FakeClock()
    )
    with pytest.raises(store_mod.GuideError) as info:
        big_guide.countries()
    assert info.value.reason == "response_too_large"


def test_country_playlist_404_is_cached_empty(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod, **_de_404(store_mod)))
    clock = FakeClock()
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=clock)

    result = guide.search(country="DE", query="ard")
    assert result["ok"] is True
    assert result["matched"] == 0 and result["results"] == []
    assert result["cache"]["state"] == "not_found"
    assert result["cache"]["http_status"] == 404
    assert any("404" in note and "no M3U playlist" in note for note in result["notes"])
    assert (tmp_path / "data" / "playlists" / "DE.json").exists()
    cached = json.loads((tmp_path / "data" / "playlists" / "DE.json").read_text(encoding="utf-8"))
    assert cached["not_found"] is True and cached["entries"] == []

    calls = len(fetcher.calls)
    second = guide.search(country="DE", query="ard")
    assert second["cache"]["state"] == "hit"
    assert second["matched"] == 0
    assert len(fetcher.calls) == calls

    countries = guide.countries()
    de_row = [row for row in countries["countries"] if row["code"] == "DE"][0]
    assert de_row["cached"] is True
    assert de_row["channel_count"] == 0
    assert de_row["playlist_not_found"] is True

    status = guide.status()
    playlist_info = status["cache"]["country_playlists"]
    assert playlist_info["cached"] == 1
    assert playlist_info["not_found"] == 1
    assert playlist_info["total_entries"] == 0
    assert playlist_info["items"][0]["code"] == "DE"
    assert playlist_info["items"][0]["not_found"] is True
    assert status["dataset"]["cached_country_entries"] == 0


def test_corrupt_cache_files_are_refetched(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=FakeClock())
    guide.countries()
    meta_path = tmp_path / "data" / "meta.json"
    meta_path.write_text("{not json", encoding="utf-8")
    repaired = guide.countries()
    assert repaired["cache"]["state"] == "refetched"
    assert len(fetcher.calls) == 4
    assert json.loads(meta_path.read_text(encoding="utf-8"))["kind"] == "meta"

    guide.search(country="US", query="cbc")
    playlist_path = tmp_path / "data" / "playlists" / "US.json"
    playlist_path.write_text('{"kind":"playlist","scope":"US"}', encoding="utf-8")
    calls = len(fetcher.calls)
    repaired_search = guide.search(country="US", query="cbc")
    assert repaired_search["cache"]["state"] == "refetched"
    assert len(fetcher.calls) == calls + 1
    assert json.loads(playlist_path.read_text(encoding="utf-8"))["entry_count"] == US_ENTRIES


def test_cache_write_failure_still_returns_results(tmp_path):
    store_mod = submodule("store")
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    services = SimpleNamespace(data_dir=blocker, settings=FakeSettings({}))
    guide = store_mod.GuideStore(
        services, fetcher=FakeFetcher(_routes(store_mod)), clock=FakeClock()
    )
    result = guide.search(country="US", query="cbc")
    assert result["ok"] is True and result["matched"] == 1
    assert result["cache"]["state"] == "refetched"
    assert "could not be written" in result["cache"]["warning"]
    assert guide.status()["ok"] is True


# ── search behaviour ──────────────────────────────────────────────────────────


def test_search_query_tokens_relevance_and_limit_clamping(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=FakeClock())

    assert guide.search(query="cbc news", country="US")["matched"] == 1
    assert guide.search(query="CBC missing", country="US")["matched"] == 0
    assert guide.search(query="cbcnews", country="US")["results"][0]["channel_id"] == "CBCNews.us"
    fox = guide.search(query="fox", country="US")
    assert fox["matched"] == 1 and fox["streams_matched"] == 2
    assert fox["results"][0]["stream_count"] == 2
    assert fox["results"][0]["stream_url"] == "http://stream.example/fox-sd.m3u8"

    with pytest.raises(store_mod.GuideError) as info:
        guide.search()
    assert info.value.reason == "invalid_query"
    with pytest.raises(store_mod.GuideError) as info:
        guide.search(query="   ")
    assert info.value.reason == "invalid_query"

    all_us = guide.search(country="US")
    assert all_us["matched"] == 7
    assert all_us["returned"] == 7 and all_us["truncated"] is False
    assert {row["channel_id"] for row in all_us["results"]} == {
        "CBCNews.us",
        "ESPN.us",
        "Fox.us",
        "HeaderTV.us",
        "KidsOne.us",
        "Docs.us",
        "MusicOne.us",
    }

    two = guide.search(country="US", limit=2)
    assert two["limit"] == 2 and two["returned"] == 2 and two["truncated"] is True
    assert guide.search(country="US", limit=0)["limit"] == 1
    assert guide.search(country="US", limit=0)["returned"] == 1
    assert guide.search(country="US", limit=999)["limit"] == 50

    capped_fetcher = FakeFetcher(_routes(store_mod))
    capped = store_mod.GuideStore(
        _services(tmp_path / "capped", {"max_results": 2}),
        fetcher=capped_fetcher,
        clock=FakeClock(),
    )
    assert capped.search(country="US")["limit"] == 2
    capped_result = capped.search(country="US", limit=50)
    assert capped_result["limit"] == 2 and capped_result["returned"] == 2
    assert capped_result["truncated"] is True


def test_search_categories_rows_notes_and_normalization(tmp_path):
    store_mod = submodule("store")
    guide = store_mod.GuideStore(
        _services(tmp_path), fetcher=FakeFetcher(_routes(store_mod)), clock=FakeClock()
    )

    news = guide.search(country="US", category="news")
    assert {row["channel_id"] for row in news["results"]} == {
        "CBCNews.us",
        "Fox.us",
        "HeaderTV.us",
    }
    assert news["streams_matched"] == 3
    fox_news = [row for row in news["results"] if row["channel_id"] == "Fox.us"][0]
    assert fox_news["stream_count"] == 1  # only Fox.us@SD carries News

    sports = guide.search(country="US", category="sports")
    assert [row["channel_id"] for row in sports["results"]] == ["ESPN.us"]
    assert sports["results"][0]["source_notes"] == ["Geo-blocked"]
    assert sports["results"][0]["quality"] == "1080p"

    assert [row["channel_id"] for row in guide.search(country="US", category="documentary")["results"]] == ["Docs.us"]
    assert [row["channel_id"] for row in guide.search(country="US", category="music")["results"]] == ["MusicOne.us"]
    assert [row["channel_id"] for row in guide.search(country="US", category="kids")["results"]] == ["KidsOne.us"]
    assert guide.search(category="documentary")["matched"] == 1

    header = guide.search(country="US", query="header")["results"][0]
    assert header["logo"] is None  # javascript: logo rejected
    assert header["source_notes"] == [
        "custom HTTP headers may be needed (see iptv_channel or iptv_streams)"
    ]
    assert header["language"] is None
    for key in (
        "channel_id",
        "name",
        "country",
        "category",
        "language",
        "logo",
        "stream_url",
        "quality",
        "source_notes",
    ):
        assert key in header

    result = guide.search(country="US", query="cbc")
    assert any("language is null" in note for note in result["notes"])
    assert any("never fetches" in note for note in result["notes"])
    assert any("Adult (xxx)" in note for note in result["notes"])
    assert "disclaimer" in result and "publicly available stream links" in result["disclaimer"]
    assert all(
        row["stream_url"].startswith(("http://", "https://")) for row in result["results"]
    )

    with pytest.raises(store_mod.GuideError) as info:
        guide.search(country="US", category="cooking")
    assert info.value.reason == "invalid_category"
    assert "Valid categories:" in str(info.value)
    with pytest.raises(store_mod.GuideError) as info:
        guide.search(country="US", category="news;drop")
    assert info.value.reason == "invalid_category"


def test_adult_entries_filtered_by_default(tmp_path):
    store_mod = submodule("store")
    guide = store_mod.GuideStore(
        _services(tmp_path), fetcher=FakeFetcher(_routes(store_mod)), clock=FakeClock()
    )
    assert guide.search(country="US", query="adult")["matched"] == 0
    default_ids = {row["channel_id"] for row in guide.search(country="US")["results"]}
    assert "AdultOne.us" not in default_ids
    explicit = guide.search(country="US", category="xxx")
    assert [row["channel_id"] for row in explicit["results"]] == ["AdultOne.us"]

    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(channel_id="AdultOne.us")
    assert info.value.reason == "adult_filtered"
    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(name="Adult One", country="US")
    assert info.value.reason == "adult_filtered"
    with pytest.raises(store_mod.GuideError) as info:
        guide.streams(channel_id="AdultOne.us")
    assert info.value.reason == "adult_filtered"
    assert guide.streams(query="adult", country="US")["matched"] == 0
    assert guide.streams(query="adult", country="US", category="xxx")["matched"] == 1

    allowed = store_mod.GuideStore(
        _services(tmp_path / "adult", {"include_adult": True}),
        fetcher=FakeFetcher(_routes(store_mod)),
        clock=FakeClock(),
    )
    assert allowed.search(country="US", query="adult")["matched"] == 1
    detail = allowed.channel(channel_id="AdultOne.us")
    assert detail["is_nsfw"] is True and detail["stream_count"] == 1
    assert allowed.streams(channel_id="AdultOne.us")["matched"] == 1


# ── channels and streams ──────────────────────────────────────────────────────


def test_channel_detail_by_id_derivation_and_global_fallback(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod, **_de_404(store_mod)))
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=FakeClock())

    detail = guide.channel(channel_id="Fox.us")
    assert detail["channel_id"] == "Fox.us"
    assert detail["name"] == "Fox"
    assert detail["country"] == "US" and detail["country_name"] == "United States"
    assert detail["category"] == "general"
    assert detail["categories"] == ["general", "news"]
    assert detail["language"] is None
    assert detail["logo"] == "https://img.example/fox.png"
    assert detail["is_nsfw"] is False
    assert detail["stream_count"] == 2
    assert detail["streams"][0] == {
        "tvg_id": "Fox.us@SD",
        "feed": "SD",
        "quality": "480p",
        "stream_url": "http://stream.example/fox-sd.m3u8",
        "source_notes": ["Not 24/7"],
    }
    east = detail["streams"][1]
    assert east["tvg_id"] == "Fox.us@East"
    assert east["feed"] == "East" and east["quality"] == "1080p"
    assert east["http_user_agent"] == "EvaTestUA/1.0"
    assert east["http_referrer"] == "https://ref.example/"
    assert any("custom HTTP headers" in note for note in east["source_notes"])
    urls = [call["url"] for call in fetcher.calls]
    assert store_mod.COUNTRY_PLAYLIST_URL.format(code="us") in urls
    assert store_mod.GLOBAL_PLAYLIST_URL not in urls

    single = guide.channel(channel_id="Fox.us@East")
    assert single["stream_count"] == 1
    assert single["streams"][0]["feed"] == "East"
    assert single["streams"][0]["quality"] == "1080p"

    # id whose derived-country playlist is a 404 falls back to the global playlist
    ard = guide.channel(channel_id="ARD.de")
    assert ard["channel_id"] == "ARD.de" and ard["name"] == "ARD"
    assert ard["country"] == "DE" and ard["country_name"] == "Germany"
    assert ard["stream_count"] == 1
    assert ard["streams"][0]["stream_url"] == "https://stream.example/ard.m3u8"
    assert store_mod.GLOBAL_PLAYLIST_URL in [call["url"] for call in fetcher.calls]

    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(channel_id="Nope.us")
    assert info.value.reason == "not_found"
    with pytest.raises(store_mod.GuideError) as info:
        guide.channel()
    assert info.value.reason == "invalid_query"
    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(channel_id="Bad ID!")
    assert info.value.reason == "invalid_query"


def test_channel_by_exact_name_ambiguity_and_scope(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod, **_de_404(store_mod)))
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=FakeClock())

    ca = guide.channel(name="cbc news", country="CA")
    assert ca["channel_id"] == "CBCNews.ca"
    assert ca["country"] == "CA" and ca["country_name"] == "Canada"
    assert ca["stream_count"] == 1
    assert ca["streams"][0]["quality"] == "1080p"
    assert ca["streams"][0]["stream_url"] == "https://stream.example/cbc-ca.m3u8"
    assert "other_matches" not in ca

    global_choice = guide.channel(name="CBC News")
    assert global_choice["channel_id"] == "CBCNews.us"
    assert global_choice["other_matches"] == ["CBCNews.ca"]
    assert global_choice["stream_count"] == 1

    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(name="CBC")
    assert info.value.reason == "not_found"
    assert "iptv_search" in str(info.value)
    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(name="Does Not Exist")
    assert info.value.reason == "not_found"
    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(name="   ")
    assert info.value.reason == "invalid_query"

    # explicit country restricts an id lookup; no global fallback
    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(channel_id="CBCNews.us", country="CA")
    assert info.value.reason == "not_found"

    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(name="ARD", country="DE")
    assert info.value.reason == "not_found"
    assert "404" in str(info.value)

    with pytest.raises(store_mod.GuideError) as info:
        guide.channel(name="CBC News", country="ZZ")
    assert info.value.reason == "invalid_country"


def test_channel_name_expands_all_feeds_of_the_matched_channel(tmp_path):
    store_mod = submodule("store")
    countries = [{"name": "United Kingdom", "code": "UK", "languages": ["eng"], "flag": "🇬🇧"}]
    categories = [{"id": "news", "name": "News", "description": None}]
    m3u = (
        "#EXTM3U\r\n"
        '#EXTINF:-1 tvg-id="BBCNews.uk@UK" group-title="News",BBC News (576p)\r\n'
        "https://stream.example/uk.m3u8\r\n"
        '#EXTINF:-1 tvg-id="BBCNews.uk@Africa" group-title="News",BBC News Africa (720p)\r\n'
        "https://stream.example/africa.m3u8\r\n"
        '#EXTINF:-1 tvg-id="BBCNews.uk@UKHD" group-title="News",BBC News UK HD (1080p)\r\n'
        "https://stream.example/ukhd.m3u8\r\n"
        '#EXTINF:-1 tvg-id="Other.uk@SD" group-title="News",Other News (480p)\r\n'
        "https://stream.example/other.m3u8\r\n"
    )
    routes = {
        store_mod.COUNTRIES_URL: json.dumps(countries).encode("utf-8"),
        store_mod.CATEGORIES_URL: json.dumps(categories).encode("utf-8"),
        store_mod.COUNTRY_PLAYLIST_URL.format(code="uk"): m3u.encode("utf-8"),
        store_mod.GLOBAL_PLAYLIST_URL: m3u.encode("utf-8"),
    }
    guide = store_mod.GuideStore(
        _services(tmp_path), fetcher=FakeFetcher(routes), clock=FakeClock()
    )
    detail = guide.channel(name="BBC News", country="UK")
    assert detail["channel_id"] == "BBCNews.uk"
    assert detail["stream_count"] == 3
    assert [stream["feed"] for stream in detail["streams"]] == ["UK", "Africa", "UKHD"]
    assert detail["categories"] == ["news"]
    assert detail["country"] == "UK"
    variant = guide.channel(name="BBC News Africa", country="UK")
    assert variant["channel_id"] == "BBCNews.uk" and variant["stream_count"] == 3
    listing = guide.streams(channel_id="BBCNews.uk", country="UK")
    assert listing["matched"] == 3 and listing["matched_channels"] == 1


def test_streams_resolves_channel_feeds_and_search(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod))
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=FakeClock())

    result = guide.streams(channel_id="Fox.us")
    assert result["scope"] == "channel"
    assert result["channel_id"] == "Fox.us"
    assert result["matched"] == 2 and result["matched_channels"] == 1
    assert result["returned"] == 2 and result["truncated"] is False
    first, second = result["streams"]
    assert first["stream_url"] == "http://stream.example/fox-sd.m3u8"
    assert first["feed"] == "SD" and first["quality"] == "480p"
    assert first["source_notes"] == ["Not 24/7"]
    assert "http_user_agent" not in first
    assert second["stream_url"] == "https://stream.example/fox-east.m3u8"
    assert second["feed"] == "East" and second["quality"] == "1080p"
    assert second["http_user_agent"] == "EvaTestUA/1.0"
    assert second["http_referrer"] == "https://ref.example/"
    assert any("custom HTTP headers" in note for note in second["source_notes"])
    assert all(row["channel_id"] == "Fox.us" and row["name"] == "Fox" for row in result["streams"])
    assert all(row["country"] == "US" for row in result["streams"])
    assert all(row["language"] is None for row in result["streams"])

    east = guide.streams(channel_id="Fox.us@East")
    assert east["matched"] == 1 and east["streams"][0]["feed"] == "East"

    ca_feed = guide.streams(channel_id="Fox.us@CA", country="CA")
    assert ca_feed["matched"] == 1
    assert ca_feed["country"] == "CA"
    assert ca_feed["streams"][0]["stream_url"] == "https://stream.example/fox-ca.m3u8"
    assert ca_feed["streams"][0]["country"] == "CA"

    ca_global = guide.streams(channel_id="Fox.us@CA")
    assert ca_global["matched"] == 1
    assert ca_global["streams"][0]["feed"] == "CA"

    with pytest.raises(store_mod.GuideError) as info:
        guide.streams(channel_id="Fox.us@Mars")
    assert info.value.reason == "not_found"
    assert "East" in str(info.value) and "SD" in str(info.value)

    bbc = guide.streams(query="bbc news", country="UK")
    assert bbc["matched"] == 2 and bbc["matched_channels"] == 1
    assert {row["stream_url"] for row in bbc["streams"]} == {
        "https://stream.example/bbc.m3u8",
        "https://stream.example/bbc-hd.m3u8",
    }
    assert all(row["channel_id"] == "BBCNews.uk" for row in bbc["streams"])

    limited = guide.streams(query="bbc news", country="UK", limit=1)
    assert limited["limit"] == 1 and limited["returned"] == 1 and limited["truncated"] is True
    assert guide.streams(query="bbc news", country="UK", limit=999)["limit"] == 50

    with pytest.raises(store_mod.GuideError) as info:
        guide.streams()
    assert info.value.reason == "invalid_query"
    with pytest.raises(store_mod.GuideError) as info:
        guide.streams(country="US", category="news")
    assert info.value.reason == "invalid_query"


# ── status ────────────────────────────────────────────────────────────────────


def test_status_reports_sources_cache_state_and_counts_without_network(tmp_path):
    store_mod = submodule("store")
    fetcher = FakeFetcher({})  # any request raises AssertionError
    clock = FakeClock()
    guide = store_mod.GuideStore(_services(tmp_path), fetcher=fetcher, clock=clock)

    status = guide.status()
    assert status["ok"] is True
    assert status["plugin"] == "iptv-guide" and status["version"] == "0.1.0"
    assert status["directory"] == "IPTV-org"
    assert status["settings"] == {
        "cache_ttl_hours": 24,
        "request_timeout_seconds": 20,
        "max_results": 50,
        "include_adult": False,
    }
    assert "countries.json" in status["sources"]["countries"]
    assert "categories.json" in status["sources"]["categories"]
    assert "index.m3u" in status["sources"]["global_playlist"]
    assert "{code}.m3u" in status["sources"]["country_playlist"]
    assert "channels.json" in status["sources"]["not_downloaded"]["channels_api"]
    assert "streams.json" in status["sources"]["not_downloaded"]["streams_api"]
    assert status["cache"]["dir"] == str(tmp_path / "data")
    assert status["cache"]["metadata"]["state"] == "missing"
    assert status["cache"]["metadata"]["present"] is False
    assert status["cache"]["metadata"]["countries"] is None
    assert status["cache"]["global_playlist"]["state"] == "missing"
    assert status["cache"]["country_playlists"]["cached"] == 0
    assert status["dataset"] == {
        "countries": None,
        "categories": None,
        "global_entries": None,
        "cached_country_entries": 0,
    }
    assert any("never fetches" in note for note in status["notes"])
    assert "publicly available stream links" in status["disclaimer"]
    assert fetcher.calls == []

    fetcher.routes = _routes(store_mod)
    guide.search(country="US", query="cbc")
    guide.search(query="bbc")
    calls_after_warm = len(fetcher.calls)
    warm = guide.status()
    assert fetcher.calls and len(fetcher.calls) == calls_after_warm  # status itself is offline
    meta = warm["cache"]["metadata"]
    assert meta["present"] is True and meta["state"] == "fresh" and meta["fresh"] is True
    assert meta["countries"] == 4 and meta["categories"] == 8
    assert meta["fetched_at"] == "2027-01-02T14:00:00Z"
    assert meta["age_hours"] == 0.0
    global_info = warm["cache"]["global_playlist"]
    assert global_info["present"] is True and global_info["state"] == "fresh"
    assert global_info["entries"] == GLOBAL_ENTRIES and global_info["skipped"] == GLOBAL_SKIPPED
    playlists = warm["cache"]["country_playlists"]
    assert playlists["cached"] == 1 and playlists["fresh"] == 1
    assert playlists["not_found"] == 0 and playlists["total_entries"] == US_ENTRIES
    assert playlists["items"][0]["code"] == "US"
    assert playlists["items"][0]["entries"] == US_ENTRIES
    assert warm["dataset"] == {
        "countries": 4,
        "categories": 8,
        "global_entries": GLOBAL_ENTRIES,
        "cached_country_entries": US_ENTRIES,
    }

    clock.advance(25 * 3600)
    stale = guide.status()
    assert stale["cache"]["metadata"]["state"] == "stale"
    assert stale["cache"]["metadata"]["fresh"] is False
    assert stale["cache"]["metadata"]["age_hours"] == 25.0
    assert stale["cache"]["global_playlist"]["state"] == "stale"
    assert stale["cache"]["country_playlists"]["fresh"] == 0
    assert len(fetcher.calls) == calls_after_warm

    # corrupt manifest: status still succeeds and recovers metadata counts from meta.json
    (tmp_path / "data" / "manifest.json").write_text("not json", encoding="utf-8")
    recovered = guide.status()
    assert recovered["ok"] is True
    assert recovered["cache"]["metadata"]["present"] is True
    assert recovered["cache"]["metadata"]["countries"] == 4
    assert recovered["cache"]["metadata"]["categories"] == 8


def test_settings_are_clamped_and_parsed(tmp_path):
    store_mod = submodule("store")
    guide = store_mod.GuideStore(
        _services(
            tmp_path,
            {
                "cache_ttl_hours": 0,
                "request_timeout_seconds": 999,
                "max_results": 500,
                "include_adult": "yes",
            },
        ),
        fetcher=FakeFetcher(_routes(store_mod)),
        clock=FakeClock(),
    )
    settings = guide.status()["settings"]
    assert settings == {
        "cache_ttl_hours": 1,
        "request_timeout_seconds": 120,
        "max_results": 50,
        "include_adult": True,
    }
    other = store_mod.GuideStore(
        _services(
            tmp_path / "other",
            {
                "cache_ttl_hours": "abc",
                "request_timeout_seconds": None,
                "max_results": -5,
                "include_adult": "0",
            },
        ),
        fetcher=FakeFetcher(_routes(store_mod)),
        clock=FakeClock(),
    )
    assert other.status()["settings"] == {
        "cache_ttl_hours": 24,
        "request_timeout_seconds": 20,
        "max_results": 1,
        "include_adult": False,
    }
    assert other.search(country="US", limit=50)["limit"] == 1


# ── handlers, TestHost and CLI ────────────────────────────────────────────────


def test_handlers_return_tool_errors_instead_of_raising(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    result = tools.handle_search(services, tools.IptvSearchParams())
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_query"
    result = tools.handle_channel(services, tools.IptvChannelParams())
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_query"
    result = tools.handle_streams(services, tools.IptvStreamsParams())
    assert isinstance(result, ToolError) and result.details["reason"] == "invalid_query"

    fetcher = FakeFetcher({})
    fetcher.error = urllib.error.URLError("offline")
    monkeypatch.setattr(store_mod, "fetch_url", fetcher)
    result = tools.handle_search(services, tools.IptvSearchParams(country="US"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "network_error"
    result = tools.handle_countries(services, tools.IptvCountriesParams())
    assert isinstance(result, ToolError) and result.details["reason"] == "network_error"
    result = tools.handle_channel(services, tools.IptvChannelParams(channel_id="Fox.us"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network_error"
    result = tools.handle_streams(services, tools.IptvStreamsParams(query="bbc"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network_error"

    def boom(*args, **kwargs):
        raise RuntimeError("surprise")

    monkeypatch.setattr(store_mod.GuideStore, "search", boom)
    result = tools.handle_search(services, tools.IptvSearchParams(query="cbc"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"
    assert isinstance(tools.handle_status(services), dict)


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "fetch_url", FakeFetcher(_routes(store_mod)))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="iptv-guide") as host:
        status = host.call_tool("iptv_status", {})
        assert status["ok"] is True and status["plugin"] == "iptv-guide"

        search = host.call_tool("iptv_search", {"query": "cbc", "country": "US"})
        assert search["results"][0]["channel_id"] == "CBCNews.us"

        countries = host.call_tool("iptv_countries", {})
        assert countries["total"] == 4
        us_row = [row for row in countries["countries"] if row["code"] == "US"][0]
        assert us_row["channel_count"] == US_ENTRIES

        channel = host.call_tool("iptv_channel", {"channel_id": "Fox.us"})
        assert channel["stream_count"] == 2
        assert channel["streams"][1]["http_user_agent"] == "EvaTestUA/1.0"

        streams = host.call_tool("iptv_streams", {"query": "bbc news"})
        assert streams["matched"] == 2 and streams["matched_channels"] == 1

        err = host.call_tool("iptv_search", {"query": "cbc", "country": "ZZ"})
        assert isinstance(err, ToolError) and err.details["reason"] == "invalid_country"
        err = host.call_tool("iptv_channel", {"name": "Missing Channel"})
        assert isinstance(err, ToolError) and err.details["reason"] == "not_found"
        # DE has no playlist route in the fixture fetcher: the unexpected-request error
        # becomes a network_error ToolError rather than raising.
        err = host.call_tool("iptv_search", {"country": "DE"})
        assert isinstance(err, ToolError) and err.details["reason"] == "network_error"
        with pytest.raises(ArgumentError):
            host.call_tool("iptv_search", {"limit": "many"})
        with pytest.raises(ArgumentError):
            host.call_tool("iptv_search", {"query": "cbc", "bogus": 1})


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fetcher = FakeFetcher(_routes(store_mod, **_de_404(store_mod)))
    monkeypatch.setattr(store_mod, "fetch_url", fetcher)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="iptv-guide") as host:
        root = host.run_command("iptv", {})
        assert root.status == 0 and "Usage: eva iptv" in root.text
        assert "eva iptv search" in root.text and "never fetches" in root.text

        status_json = host.run_command("iptv status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "iptv-guide"
        status_text = host.run_command("iptv status", {})
        assert status_text.status == 0
        assert "IPTV Guide" in status_text.text and "Cache:" in status_text.text

        search_json = host.run_command(
            "iptv search", {"query": "cbc", "country": "US", "json": True}
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["results"][0]["channel_id"] == "CBCNews.us"
        search_text = host.run_command("iptv search", {"query": "fox", "country": "US"})
        assert search_text.status == 0
        assert "Fox (Fox.us)" in search_text.text
        assert "stream.example/fox-sd.m3u8" in search_text.text
        search_argv = host.run_command(
            "iptv search", ["--query", "cbc", "--country", "US", "--json"]
        )
        assert search_argv.status == 0
        assert json.loads(search_argv.text)["limit"] == 20

        countries_json = host.run_command("iptv countries", {"json": True})
        assert countries_json.status == 0
        assert json.loads(countries_json.text)["total"] == 4
        countries_text = host.run_command("iptv countries", {"limit": 2})
        assert countries_text.status == 0
        assert "Canada" in countries_text.text and "truncated at limit 2" in countries_text.text

        channel_json = host.run_command(
            "iptv channel", {"channel_id": "Fox.us", "json": True}
        )
        assert channel_json.status == 0
        assert len(json.loads(channel_json.text)["streams"]) == 2
        channel_text = host.run_command("iptv channel", {"channel_id": "Fox.us"})
        assert channel_text.status == 0
        assert "Fox (Fox.us)" in channel_text.text and "1080p" in channel_text.text
        assert "headers: http_user_agent, http_referrer" in channel_text.text
        channel_argv = host.run_command(
            "iptv channel", ["--channel-id", "Fox.us", "--json"]
        )
        assert channel_argv.status == 0
        assert json.loads(channel_argv.text)["channel_id"] == "Fox.us"

        streams_json = host.run_command(
            "iptv streams", {"channel_id": "Fox.us", "json": True}
        )
        assert streams_json.status == 0
        assert json.loads(streams_json.text)["matched"] == 2
        streams_text = host.run_command("iptv streams", {"query": "bbc"})
        assert streams_text.status == 0
        assert "BBC News" in streams_text.text

        missing_channel = host.run_command("iptv channel", {})
        assert missing_channel.status == 1 and missing_channel.text.startswith("✗")
        missing_streams = host.run_command("iptv streams", {})
        assert missing_streams.status == 1 and missing_streams.text.startswith("✗")
        empty_search = host.run_command("iptv search", {})
        assert empty_search.status == 1 and empty_search.text.startswith("✗")
        bad_country = host.run_command("iptv search", {"country": "ZZ"})
        assert bad_country.status == 1 and bad_country.text.startswith("✗")
        unknown_channel = host.run_command("iptv channel", {"channel_id": "Nope.us"})
        assert unknown_channel.status == 1 and unknown_channel.text.startswith("✗")
        not_found_streams = host.run_command("iptv streams", {"query": "cbc", "country": "ZZ"})
        assert not_found_streams.status == 1 and not_found_streams.text.startswith("✗")
        no_playlist = host.run_command("iptv search", {"country": "DE"})
        assert no_playlist.status == 0
        assert "404" in no_playlist.text
