"""Podcast Scout: normalization, parsing and dedupe edge cases (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk.testing import FakeServices

from podcast_scout_test_support import ROOT, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _store(tmp_path, *, fetcher=None, clock=None, **settings):
    store_mod = submodule("store")
    services = _services(tmp_path, **settings)
    kwargs = {"fetcher": fetcher}
    if clock is not None:
        kwargs["clock"] = clock
    return store_mod.PodcastStore(services, **kwargs)


def test_feed_key_canonicalizes_host_scheme_slash_and_fragment():
    store_mod = submodule("store")
    key = store_mod._feed_key
    assert key("HTTPS://Example.COM/Feed/") == "https://example.com/Feed"
    assert key("https://example.com/Feed#section") == "https://example.com/Feed"
    assert key("https://example.com:443/Feed") == "https://example.com:443/Feed"
    # Query strings are preserved; feeds often need their query token.
    assert key("https://example.com/feed?rssID=1") == "https://example.com/feed?rssID=1"
    assert key("https://example.com/feed?rssID=1") != key("https://example.com/feed?rssID=2")
    assert key(None) is None
    assert key("") is None
    assert key("not a url") == "not a url"


def test_http_url_accepts_only_absolute_http_and_https():
    store_mod = submodule("store")
    accept = store_mod._http_url
    assert accept("https://example.com/a.jpg") == "https://example.com/a.jpg"
    assert accept(" http://example.com/a.jpg ") == "http://example.com/a.jpg"
    assert accept("ftp://example.com/a.jpg") is None
    assert accept("javascript:alert(1)") is None
    assert accept("//example.com/a.jpg") is None
    assert accept("https://example.com/a b.jpg") is None
    assert accept("https://") is None
    assert accept("https://example.com:bad/a.jpg") is None
    assert accept(None) is None


def test_normalize_itunes_podcast_edges():
    store_mod = submodule("store")
    normalize = store_mod.normalize_itunes_podcast

    assert normalize("not a dict") is None
    assert normalize({"kind": "podcast"}) is None

    row = {
        "trackId": 99,
        "trackName": "Fallback Name",
        "feedUrl": "ftp://example.com/feed",
        "artworkUrl30": "https://example.com/30.jpg",
        "artistName": "  Host   Name ",
        "genres": ["Tech", "Tech", " Science "],
        "trackCount": "not-a-number",
    }
    item = normalize(row)
    assert item == {
        "id": "99",
        "title": "Fallback Name",
        "artist": "Host Name",
        "feed_url": None,  # non-http feed URL rejected
        "artwork": "https://example.com/30.jpg",
        "genres": ["Tech", "Science"],
        "episode_count": None,
        "source": "apple",
    }

    # artworkUrl600 wins over smaller sizes; collectionId wins over trackId.
    row = {
        "collectionId": 10,
        "trackId": 11,
        "collectionName": "Show",
        "artworkUrl30": "https://example.com/30.jpg",
        "artworkUrl100": "https://example.com/100.jpg",
        "artworkUrl600": "https://example.com/600.jpg",
        "feedUrl": "http://example.com/feed.xml",
        "trackCount": 4.0,
    }
    item = normalize(row)
    assert item["id"] == "10"
    assert item["artwork"] == "https://example.com/600.jpg"
    assert item["feed_url"] == "http://example.com/feed.xml"
    assert item["episode_count"] == 4


def test_normalize_podcast_index_feed_edges():
    store_mod = submodule("store")
    normalize = store_mod.normalize_podcast_index_feed

    assert normalize("nope") is None
    assert normalize({"id": 1}) is None

    row = {
        "id": 55,
        "title": " Show ",
        "author": " ",
        "ownerName": "Owner",
        "url": "ftp://bad/feed",
        "originalUrl": "https://example.com/orig.xml",
        "artwork": "not-a-url",
        "image": "https://example.com/image.png",
        "categories": {"1": "News", "2": "News", "3": "Tech"},
        "episodeCount": 12.5,
    }
    item = normalize(row)
    assert item == {
        "id": "55",
        "title": "Show",
        "artist": "Owner",
        "feed_url": "https://example.com/orig.xml",
        "artwork": "https://example.com/image.png",
        "genres": ["News", "Tech"],
        "episode_count": None,
        "source": "podcastindex",
    }
    trend = normalize({"title": "T", "trendScore": "7"}, include_trend=True)
    assert trend["trend_score"] == 7
    assert "trend_score" not in normalize({"title": "T", "trendScore": 7})


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("4718", 4718),
        (4718, 4718),
        ("3600.4", 3600),
        ("01:02:03", 3723),
        ("1:02:03", 3723),
        ("45:30", 2730),
        ("1:02.5", 63),
        ("00:00:00", 0),
        (" 10 : 05 ", 605),
        ("bad", None),
        ("", None),
        (None, None),
        ("1:2:3:4", None),
        ("-5", None),
        ("-1:20", None),
        ("n/a", None),
    ],
)
def test_parse_duration_variants(raw, expected):
    store_mod = submodule("store")
    assert store_mod.parse_duration(raw) == expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Thu, 31 Dec 2026 00:05:00 -0000", "2026-12-31T00:05:00Z"),
        ("Mon, 28 Dec 2026 14:15:00 +0000", "2026-12-28T14:15:00Z"),
        ("Mon, 28 Dec 2026 09:15:00 -0500", "2026-12-28T14:15:00Z"),
        ("2026-12-30T09:31:00Z", "2026-12-30T09:31:00Z"),
        ("2026-12-30T09:31:00+02:00", "2026-12-30T07:31:00Z"),
        ("2026-12-30T09:31:00", "2026-12-30T09:31:00Z"),
        ("not a date", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_published_variants(raw, expected):
    store_mod = submodule("store")
    assert store_mod.normalize_published(raw) == expected


def test_merge_search_results_enriches_apple_and_prioritizes_it():
    store_mod = submodule("store")
    apple = [
        {
            "id": "1",
            "title": "Apple Show",
            "artist": None,
            "feed_url": "https://Example.com/feed/",
            "artwork": None,
            "genres": [],
            "episode_count": None,
            "source": "apple",
        }
    ]
    pi = [
        {
            "id": "99",
            "title": "PI Title",
            "artist": "PI Author",
            "feed_url": "https://example.com/feed",
            "artwork": "https://example.com/art.jpg",
            "genres": ["Tech"],
            "episode_count": 42,
            "source": "podcastindex",
        },
        {
            "id": "100",
            "title": "Second PI",
            "artist": None,
            "feed_url": "https://example.com/other",
            "artwork": None,
            "genres": [],
            "episode_count": None,
            "source": "podcastindex",
        },
    ]
    merged = store_mod.merge_search_results(apple, pi, limit=25)
    assert len(merged) == 2
    assert merged[0]["title"] == "Apple Show"  # Apple primary identity
    assert merged[0]["artist"] == "PI Author"
    assert merged[0]["artwork"] == "https://example.com/art.jpg"
    assert merged[0]["genres"] == ["Tech"]
    assert merged[0]["episode_count"] == 42
    assert merged[0]["source"] == "apple+podcastindex"
    assert merged[1]["title"] == "Second PI"

    assert len(store_mod.merge_search_results(apple, pi, limit=1)) == 1


def test_direct_parse_rss_feed_namespace_fallbacks():
    store_mod = submodule("store")
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"
         xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <itunes:title>iTunes Channel Title</itunes:title>
        <item>
          <itunes:title>iTunes Item Title</itunes:title>
          <dc:date>2026-12-30T09:31:00Z</dc:date>
          <itunes:duration>12:34</itunes:duration>
          <link href="https://example.com/episodes/href" />
          <enclosure url="mailto:nope@example.com" />
        </item>
      </channel>
    </rss>"""
    parsed = store_mod.parse_rss_feed(xml, "https://example.com/feed", 5)
    assert parsed["podcast_title"] == "iTunes Channel Title"
    assert parsed["count"] == 1
    episode = parsed["episodes"][0]
    assert episode["title"] == "iTunes Item Title"
    assert episode["published"] == "2026-12-30T09:31:00Z"
    assert episode["duration_seconds"] == 754
    assert episode["episode_url"] == "https://example.com/episodes/href"
    assert episode["audio_url"] is None  # non-http enclosure rejected


def test_parse_rss_feed_ties_keep_feed_order_and_limit():
    store_mod = submodule("store")
    xml = b"""<rss version="2.0"><channel><title>Ties</title>
      <item><title>First same time</title><pubDate>Mon, 28 Dec 2026 14:15:00 +0000</pubDate></item>
      <item><title>Second same time</title><pubDate>Mon, 28 Dec 2026 14:15:00 +0000</pubDate></item>
      <item><title>Newer</title><pubDate>Tue, 29 Dec 2026 14:15:00 +0000</pubDate></item>
    </channel></rss>"""
    parsed = store_mod.parse_rss_feed(xml, "https://example.com/feed", 2)
    assert parsed["total_items"] == 3
    assert [e["title"] for e in parsed["episodes"]] == ["Newer", "First same time"]


def test_episodes_limit_zero_clamps_to_one(tmp_path, monkeypatch):
    monkeypatch.delenv("PODCASTINDEX_API_KEY", raising=False)
    monkeypatch.delenv("PODCASTINDEX_API_SECRET", raising=False)
    feed = (ROOT / "tests" / "fixtures" / "feed_sample.xml").read_bytes()
    calls = []

    def fetch(url, headers):
        calls.append(url)
        return feed

    store = _store(tmp_path, fetcher=fetch)
    result = store.episodes(feed_url="https://example.com/feed", limit=0)
    assert result["limit"] == 1
    assert result["count"] == 1
    assert len(calls) == 1


def test_trending_limit_clamped_in_request(tmp_path, monkeypatch):
    monkeypatch.delenv("PODCASTINDEX_API_KEY", raising=False)
    monkeypatch.delenv("PODCASTINDEX_API_SECRET", raising=False)
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        return {"status": "true", "feeds": []}

    store = _store(
        tmp_path,
        fetcher=fetch,
        podcast_index_api_key="k",
        podcast_index_api_secret="s",
    )
    result = store.trending(limit=999)
    assert result["limit"] == 25
    assert result["count"] == 0
    assert "max=25" in calls[0][0]
