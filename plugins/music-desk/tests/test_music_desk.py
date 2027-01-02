"""Music Desk tests: manifest, status, search, artist, releases, HTTP and CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from music_desk_test_support import ROOT, load_package, submodule

MBID_MILES = "561d854a-6a28-4aa7-8c99-323e6ce46c2a"
MBID_KIND_OF_BLUE = "8e8a594f-2175-38c7-a871-abb68ec363e7"
MBID_RELEASE = "a1468fae-7982-40cb-8002-166f8ad8a62a"
MBID_RECORDING = "de1e0148-6516-41eb-9740-4c5be7f07209"
COVER_URL = (
    "https://coverartarchive.org/release-group/"
    f"{MBID_KIND_OF_BLUE}/front-500"
)

ARTIST_SEARCH_RESPONSE = {
    "created": "2027-01-02T15:58:21.958Z",
    "count": 4382,
    "offset": 0,
    "artists": [
        {
            "id": MBID_MILES,
            "type": "Person",
            "score": 100,
            "name": "Miles Davis",
            "sort-name": "Davis, Miles",
            "country": "US",
            "area": {
                "id": "489ce91b-6658-3307-9877-795b68554c98",
                "name": "United States",
                "sort-name": "United States",
            },
            "disambiguation": "jazz trumpeter, bandleader, songwriter",
            "life-span": {
                "begin": "1926-05-26",
                "end": "1991-09-28",
                "ended": True,
            },
        }
    ],
}

RELEASE_SEARCH_RESPONSE = {
    "count": 535512,
    "offset": 0,
    "releases": [
        {
            "id": MBID_RELEASE,
            "score": 100,
            "title": "Kind of Blue",
            "status": "Official",
            "artist-credit": [
                {
                    "name": "Swiss Blues Authority",
                    "artist": {
                        "id": "7afb9e2b-0f0d-4be0-887d-b856f63d4ea3",
                        "name": "Swiss Blues Authority",
                    },
                    "joinphrase": "",
                }
            ],
            "release-group": {
                "id": "c35e782d-be05-380b-ac26-1b9c48878ee5",
                "title": "Kind of Blue",
                "primary-type": "Album",
            },
            "date": "2000",
            "country": "CH",
            "track-count": 12,
        }
    ],
}

RECORDING_SEARCH_RESPONSE = {
    "count": 604013,
    "offset": 0,
    "recordings": [
        {
            "id": MBID_RECORDING,
            "score": 100,
            "title": "So What",
            "length": 562000,
            "video": False,
            "artist-credit": [
                {"name": "Miles Davis", "joinphrase": " & "},
                {"name": "John Coltrane", "joinphrase": ""},
            ],
            "first-release-date": "1959-08-17",
        }
    ],
}

RELEASE_GROUP_SEARCH_RESPONSE = {
    "count": 370861,
    "offset": 0,
    "release-groups": [
        {
            "id": MBID_KIND_OF_BLUE,
            "score": 100,
            "title": "Kind of Blue",
            "primary-type": "Album",
            "secondary-types": [],
            "first-release-date": "1959-08-17",
            "artist-credit": [
                {
                    "name": "Miles Davis",
                    "artist": {"id": MBID_MILES, "name": "Miles Davis"},
                    "joinphrase": "",
                }
            ],
            "disambiguation": "",
        }
    ],
}


def _rg(mbid: str, title: str, date: str) -> dict:
    return {
        "id": mbid,
        "title": title,
        "primary-type": "Album",
        "first-release-date": date,
        "secondary-types": [],
        "disambiguation": "",
    }


def _artist_lookup_response() -> dict:
    groups = [
        _rg(
            f"{i:08x}-1111-2222-3333-{i:012x}",
            f"Album {i:02d}",
            f"{1950 + i:04d}-01-01",
        )
        for i in range(30)
    ]
    return {
        "id": MBID_MILES,
        "name": "Miles Davis",
        "sort-name": "Davis, Miles",
        "type": "Person",
        "country": "US",
        "area": {"id": "489ce91b-6658-3307-9877-795b68554c98", "name": "United States"},
        "life-span": {"begin": "1926-05-26", "end": "1991-09-28", "ended": True},
        "disambiguation": "jazz trumpeter, bandleader, songwriter",
        "relations": [
            {
                "type": "allmusic",
                "target-type": "url",
                "url": {"resource": "https://www.allmusic.com/artist/mn0000423829"},
            },
            {
                "type": "bandcamp",
                "target-type": "url",
                "url": {"resource": "https://milesdavis.bandcamp.com/"},
            },
            {
                "type": "member of band",
                "target-type": "artist",
                "artist": {"id": "abc"},
            },
        ],
        # Deliberately out of chronological order; music_artist sorts by date.
        "release-groups": list(reversed(groups)),
    }


def _services(tmp_path, *, settings=None):
    return FakeServices(
        profile_home=tmp_path, settings=settings or {}
    ).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, *, timeout=15, ua="", api_name="MusicBrainz API"):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "timeout": timeout,
                "ua": ua,
                "api_name": api_name,
            }
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {method} {url}")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _music_error(store, status: int, message: str, reason: str | None = None):
    if reason is None:
        if status == 404:
            reason = "not_found"
        elif status == 429:
            reason = "rate_limited"
        elif status in (502, 503, 504):
            reason = "service_busy"
        else:
            reason = "http_error"
    return store.MusicError(
        f"MusicBrainz API request failed (HTTP {status}): {message}",
        reason=reason,
        status=status,
    )


def _http_error(url: str, code: int, body: bytes = b"", headers=None):
    return urllib.error.HTTPError(
        url, code, "error", headers or {}, io.BytesIO(body)
    )


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def _reset_pacing(monkeypatch):
    """Keep module-level pacing state isolated between tests."""
    store = submodule("store")
    monkeypatch.setattr(store, "_last_request_at", None)
    yield


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "music_artist",
        "music_releases",
        "music_search",
        "music_status",
    ]
    for tool in module.plugin.tools:
        assert tool.toolset == "music-desk"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: music-desk" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "Eva Music Desk/0.1 (contact@example.invalid)" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "music",
        "music status",
        "music search",
        "music artist",
        "music releases",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_lists_sources_rate_limit_and_attribution(tmp_path):
    store = submodule("store")
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert set(result["sources"]) == {"musicbrainz", "cover_art_archive"}
    endpoints = result["sources"]["musicbrainz"]["endpoints"]
    assert endpoints["release_search"].endswith("limit=&inc=artists")
    assert endpoints["artist_lookup"].endswith(
        "inc=release-groups+url-rels&fmt=json"
    )
    assert result["sources"]["cover_art_archive"]["url_pattern"] == (
        "https://coverartarchive.org/release-group/{mbid}/front-500"
    )
    assert result["limits"] == {
        "default_limit": 10,
        "max_limit": 25,
        "max_release_groups": 25,
        "max_query_chars": 200,
    }
    assert result["timeout_seconds"] == 15
    assert result["user_agent"] == "Eva Music Desk/0.1 (contact@example.invalid)"
    rate = result["rate_limit"]
    assert rate["min_interval_seconds"] == 1.1
    assert rate["max_attempts"] == 4
    assert "one request per second" in rate["note"]
    assert "CC0" in result["attribution"]
    assert "CC BY-NC-SA 3.0" in result["attribution"]
    assert "copyrighted by their respective owners" in result["attribution"]
    assert any("User-Agent" in note for note in result["notes"])
    assert any("front-500" in note for note in result["notes"])


def test_user_agent_and_timeout_settings(tmp_path):
    store = submodule("store")
    custom = _services(
        tmp_path,
        settings={
            "user_agent": "  My Music App/2.0 (me@example.org)  ",
            "request_timeout_seconds": 30,
        },
    )
    assert store.user_agent(custom) == "My Music App/2.0 (me@example.org)"
    assert store.timeout_seconds(custom) == 30
    blank = _services(tmp_path, settings={"user_agent": "   "})
    assert store.user_agent(blank) == "Eva Music Desk/0.1 (contact@example.invalid)"
    long_ua = _services(tmp_path, settings={"user_agent": "x" * 500})
    assert len(store.user_agent(long_ua)) == 200
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 1})) == 5
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 500})) == 60


# ── music_search ──────────────────────────────────────────────────────────────


def test_search_artist_normalizes_and_uses_expected_params(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("musicbrainz.org/ws/2/artist/?", ARTIST_SEARCH_RESPONSE)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "  Miles Davis  ", limit=3)
    assert result["ok"] is True
    assert result["query"] == "Miles Davis"
    assert result["entity"] == "artist"
    assert result["limit"] == 3
    assert result["count"] == 1
    assert result["total"] == 4382
    assert result["results"] == [
        {
            "entity": "artist",
            "mbid": MBID_MILES,
            "name": "Miles Davis",
            "type": "Person",
            "country": "US",
            "area": "United States",
            "life_span": {
                "begin": "1926-05-26",
                "end": "1991-09-28",
                "ended": True,
            },
            "disambiguation": "jazz trumpeter, bandleader, songwriter",
            "score": 100,
        }
    ]
    url = fake.calls[0]["url"]
    assert url.startswith("https://musicbrainz.org/ws/2/artist/?")
    assert _query(url) == {"query": ["Miles Davis"], "fmt": ["json"], "limit": ["3"]}
    assert fake.calls[0]["timeout"] == 15
    assert fake.calls[0]["ua"] == "Eva Music Desk/0.1 (contact@example.invalid)"


def test_search_release_includes_artists_inc(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("musicbrainz.org/ws/2/release/?", RELEASE_SEARCH_RESPONSE)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(
        _services(tmp_path), "Kind of Blue", entity="release", limit=2
    )
    assert result["entity"] == "release"
    assert result["count"] == 1
    assert result["total"] == 535512
    assert result["results"][0] == {
        "entity": "release",
        "mbid": MBID_RELEASE,
        "title": "Kind of Blue",
        "artist": "Swiss Blues Authority",
        "type": "Album",
        "date": "2000",
        "country": "CH",
        "status": "Official",
        "track_count": 12,
        "disambiguation": None,
        "score": 100,
    }
    assert _query(fake.calls[0]["url"]) == {
        "query": ["Kind of Blue"],
        "fmt": ["json"],
        "limit": ["2"],
        "inc": ["artists"],
    }
    assert any("inc=artists" in note for note in result["notes"])


def test_search_recording_joins_artist_credits(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("musicbrainz.org/ws/2/recording/?", RECORDING_SEARCH_RESPONSE)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(
        _services(tmp_path), "So What", entity="recording", limit=5
    )
    assert result["entity"] == "recording"
    assert result["total"] == 604013
    assert result["results"][0] == {
        "entity": "recording",
        "mbid": MBID_RECORDING,
        "title": "So What",
        "artist": "Miles Davis & John Coltrane",
        "type": None,
        "date": "1959-08-17",
        "country": None,
        "length_ms": 562000,
        "video": False,
        "disambiguation": None,
        "score": 100,
    }
    assert _query(fake.calls[0]["url"]) == {
        "query": ["So What"],
        "fmt": ["json"],
        "limit": ["5"],
    }


def test_search_empty_results_and_malformed_responses(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("/ws/2/artist/?", {"count": 0, "offset": 0})])
    )
    result = store.search(services, "nobody")
    assert result["count"] == 0 and result["total"] == 0 and result["results"] == []

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("/ws/2/artist/?", {"count": 5})])
    )
    missing = tools.handle_search(services, tools.SearchParams(query="Miles"))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "invalid_response"

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("/ws/2/artist/?", ["not", "a", "dict"])])
    )
    malformed = tools.handle_search(services, tools.SearchParams(query="Miles"))
    assert isinstance(malformed, ToolError)
    assert malformed.details["reason"] == "invalid_response"

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("/ws/2/artist/?", {"count": 1, "artists": "nope"})]),
    )
    bad_list = tools.handle_search(services, tools.SearchParams(query="Miles"))
    assert isinstance(bad_list, ToolError)
    assert bad_list.details["reason"] == "invalid_response"


def test_search_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([]))
    for query in ("", "   ", "x" * 201):
        result = tools.handle_search(services, tools.SearchParams(query=query))
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_query"
    for limit in (0, 26, -1):
        result = tools.handle_search(
            services, tools.SearchParams(query="Miles", limit=limit)
        )
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_limit"
    with pytest.raises(store.MusicError) as info:
        store.search(services, "Miles", entity="album")
    assert info.value.reason == "invalid_entity"


# ── music_artist ──────────────────────────────────────────────────────────────


def test_artist_lookup_sorts_caps_groups_and_constructs_cover_urls(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                f"musicbrainz.org/ws/2/artist/{MBID_MILES}",
                _artist_lookup_response(),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.artist(_services(tmp_path), MBID_MILES.upper())
    assert result["ok"] is True
    assert result["mbid"] == MBID_MILES
    assert result["name"] == "Miles Davis"
    assert result["sort_name"] == "Davis, Miles"
    assert result["type"] == "Person"
    assert result["country"] == "US"
    assert result["area"] == "United States"
    assert result["life_span"] == {
        "begin": "1926-05-26",
        "end": "1991-09-28",
        "ended": True,
    }
    assert result["disambiguation"] == "jazz trumpeter, bandleader, songwriter"
    assert result["url_rels"] == [
        {"type": "allmusic", "url": "https://www.allmusic.com/artist/mn0000423829"},
        {"type": "bandcamp", "url": "https://milesdavis.bandcamp.com/"},
    ]
    groups = result["release_groups"]
    assert result["release_groups_count"] == 25
    assert len(groups) == 25
    assert groups[0]["title"] == "Album 00"
    assert groups[0]["date"] == "1950-01-01"
    assert groups[-1]["title"] == "Album 24"
    assert groups[-1]["date"] == "1974-01-01"
    assert groups[0]["mbid"] == "00000000-1111-2222-3333-000000000000"
    assert groups[0]["type"] == "Album"
    assert groups[0]["secondary_types"] == []
    assert groups[0]["cover_url"] == (
        "https://coverartarchive.org/release-group/"
        "00000000-1111-2222-3333-000000000000/front-500"
    )
    assert "front-500" in result["release_groups_note"]
    assert "never fetched" in result["release_groups_note"]

    url = fake.calls[0]["url"]
    assert url.startswith(f"https://musicbrainz.org/ws/2/artist/{MBID_MILES}?")
    assert _query(url) == {
        "inc": ["release-groups+url-rels"],
        "fmt": ["json"],
    }
    assert not any("coverartarchive" in call["url"] for call in fake.calls)


def test_artist_lookup_validation_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([]))
    for bad in ("", "not-a-uuid", MBID_MILES.replace("-", ""), MBID_MILES[:-1]):
        result = tools.handle_artist(services, tools.ArtistParams(mbid=bad))
        assert isinstance(result, ToolError), bad
        assert result.details["reason"] == "invalid_mbid", bad

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (
                    MBID_MILES,
                    _music_error(store, 404, "Not Found"),
                )
            ]
        ),
    )
    missing = tools.handle_artist(services, tools.ArtistParams(mbid=MBID_MILES))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert missing.details["status"] == 404

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([(MBID_MILES, {"name": "No id"})]),
    )
    malformed = tools.handle_artist(services, tools.ArtistParams(mbid=MBID_MILES))
    assert isinstance(malformed, ToolError)
    assert malformed.details["reason"] == "invalid_response"


# ── music_releases ────────────────────────────────────────────────────────────


def test_releases_search_normalizes_and_constructs_cover_url(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                "musicbrainz.org/ws/2/release-group/?",
                RELEASE_GROUP_SEARCH_RESPONSE,
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.releases(_services(tmp_path), "Kind of Blue", limit=10)
    assert result["ok"] is True
    assert result["query"] == "Kind of Blue"
    assert result["limit"] == 10
    assert result["count"] == 1
    assert result["total"] == 370861
    assert result["results"][0] == {
        "mbid": MBID_KIND_OF_BLUE,
        "title": "Kind of Blue",
        "artist": "Miles Davis",
        "primary_type": "Album",
        "secondary_types": [],
        "first_release_date": "1959-08-17",
        "disambiguation": None,
        "score": 100,
        "cover_url": COVER_URL,
    }
    assert any("may return 404" in note for note in result["notes"])
    assert _query(fake.calls[0]["url"]) == {
        "query": ["Kind of Blue"],
        "fmt": ["json"],
        "limit": ["10"],
    }
    assert not any("coverartarchive" in call["url"] for call in fake.calls)


def test_releases_validation_and_missing_cover_group_list(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("release-group/?", {"count": 0, "offset": 0})]),
    )
    empty = store.releases(services, "nobody")
    assert empty["count"] == 0 and empty["total"] == 0

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("release-group/?", {"count": 3})])
    )
    missing = tools.handle_releases(services, tools.ReleasesParams(query="x"))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "invalid_response"

    empty_query = tools.handle_releases(services, tools.ReleasesParams(query="  "))
    assert isinstance(empty_query, ToolError)
    assert empty_query.details["reason"] == "invalid_query"
    bad_limit = tools.handle_releases(
        services, tools.ReleasesParams(query="x", limit=26)
    )
    assert isinstance(bad_limit, ToolError)
    assert bad_limit.details["reason"] == "invalid_limit"


# ── HTTP layer: UA, pacing, retries, error mapping ────────────────────────────


def test_fetch_json_refuses_non_https():
    store = submodule("store")
    with pytest.raises(store.MusicError) as info:
        store.fetch_json("GET", "http://musicbrainz.org/ws/2/artist/?query=x")
    assert info.value.reason == "invalid_url"


def test_fetch_json_sends_meaningful_user_agent_and_timeout(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_pace", lambda interval: None)
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["ua"] = request.get_header("User-agent")
        seen["accept"] = request.get_header("Accept")
        seen["timeout"] = timeout
        return _FakeUrlResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = store.fetch_json(
        "GET",
        "https://musicbrainz.org/ws/2/artist/?query=Miles&fmt=json",
        timeout=15,
        ua="Custom Music Desk/1.0 (ops@example.org)",
    )
    assert result == {"ok": True}
    assert seen["ua"] == "Custom Music Desk/1.0 (ops@example.org)"
    assert seen["accept"] == "application/json"
    assert seen["timeout"] == 15


def test_pacing_enforces_minimum_interval(monkeypatch):
    store = submodule("store")
    slept = []
    monkeypatch.setattr(store, "_sleep", slept.append)
    monkeypatch.setattr(store, "_last_request_at", 100.0)
    monkeypatch.setattr(store.time, "monotonic", lambda: 100.2)
    store._pace(1.1)
    assert len(slept) == 1
    assert abs(slept[0] - 0.9) < 1e-6

    slept.clear()
    monkeypatch.setattr(store, "_last_request_at", 100.0)
    monkeypatch.setattr(store.time, "monotonic", lambda: 101.5)
    store._pace(1.1)
    assert slept == []


def test_fetch_json_retries_503_and_honours_retry_after(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_pace", lambda interval: None)
    slept = []
    monkeypatch.setattr(store, "_sleep", slept.append)
    calls = {"n": 0}

    def fake_urlopen(request, timeout=0):
        calls["n"] += 1
        if calls["n"] <= 2:
            body = json.dumps(
                {"error": "The MusicBrainz web server is currently busy. Please try again later."}
            ).encode()
            raise _http_error(
                request.full_url, 503, body, {"Retry-After": "1"}
            )
        return _FakeUrlResponse(b'{"count": 1, "artists": []}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = store.fetch_json(
        "GET", "https://musicbrainz.org/ws/2/artist/?query=Miles&fmt=json"
    )
    assert result == {"count": 1, "artists": []}
    assert calls["n"] == 3
    # attempt 1: max(1.2*1, Retry-After 1) = 1.2; attempt 2: max(1.2*2, 1) = 2.4
    assert slept == [1.2, 2.4]


def test_fetch_json_exhausts_503_retries(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_pace", lambda interval: None)
    slept = []
    monkeypatch.setattr(store, "_sleep", slept.append)
    calls = {"n": 0}

    def fake_urlopen(request, timeout=0):
        calls["n"] += 1
        body = b'{"error": "The MusicBrainz web server is currently busy. Please try again later."}'
        raise _http_error(request.full_url, 503, body, {"Retry-After": "1"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.MusicError) as info:
        store.fetch_json(
            "GET", "https://musicbrainz.org/ws/2/artist/?query=Miles&fmt=json"
        )
    assert info.value.reason == "service_busy"
    assert info.value.status == 503
    assert "currently busy" in str(info.value)
    assert calls["n"] == store.MAX_ATTEMPTS == 4
    assert [round(wait, 6) for wait in slept] == [1.2, 2.4, 3.6]


def test_fetch_json_retry_after_is_capped_and_429_maps_rate_limited(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_pace", lambda interval: None)
    slept = []
    monkeypatch.setattr(store, "_sleep", slept.append)
    calls = {"n": 0}

    def fake_urlopen(request, timeout=0):
        calls["n"] += 1
        raise _http_error(
            request.full_url,
            429,
            b'{"error": "rate limited"}',
            {"Retry-After": "60"},
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.MusicError) as info:
        store.fetch_json(
            "GET", "https://musicbrainz.org/ws/2/artist/?query=Miles&fmt=json"
        )
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert calls["n"] == 4
    assert slept == [store.RETRY_MAX_SECONDS] * 3


def test_fetch_json_does_not_retry_404_or_400(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_pace", lambda interval: None)
    slept = []
    monkeypatch.setattr(store, "_sleep", slept.append)
    calls = {"n": 0}

    def make_urlopen(code: int):
        def fake_urlopen(request, timeout=0):
            calls["n"] += 1
            raise _http_error(request.full_url, code, b'{"error": "nope"}')

        return fake_urlopen

    for code, reason in ((404, "not_found"), (400, "http_error")):
        calls["n"] = 0
        slept.clear()
        monkeypatch.setattr(urllib.request, "urlopen", make_urlopen(code))
        with pytest.raises(store.MusicError) as info:
            store.fetch_json(
                "GET",
                "https://musicbrainz.org/ws/2/artist/?query=Miles&fmt=json",
            )
        assert info.value.status == code
        assert info.value.reason == reason
        assert calls["n"] == 1
        assert slept == []


def test_fetch_json_network_and_payload_errors(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_pace", lambda interval: None)

    def dns_fail(request, timeout=0):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(urllib.request, "urlopen", dns_fail)
    with pytest.raises(store.MusicError) as info:
        store.fetch_json("GET", "https://musicbrainz.org/ws/2/artist/?query=x")
    assert info.value.reason == "network_error"
    assert "name resolution failed" in str(info.value)

    def timeout_fail(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", timeout_fail)
    with pytest.raises(store.MusicError) as info:
        store.fetch_json("GET", "https://musicbrainz.org/ws/2/artist/?query=x")
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout=0: _FakeUrlResponse(b"oops")
    )
    with pytest.raises(store.MusicError) as info:
        store.fetch_json("GET", "https://musicbrainz.org/ws/2/artist/?query=x")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b'{"count": 100}'),
    )
    with pytest.raises(store.MusicError) as info:
        store.fetch_json("GET", "https://musicbrainz.org/ws/2/artist/?query=x")
    assert info.value.reason == "response_too_large"


def test_retry_after_parser():
    store = submodule("store")
    assert store._retry_after("2") == 2.0
    assert store._retry_after("0") == 0.0
    assert store._retry_after(None) is None
    assert store._retry_after("soon") is None
    assert store._retry_after("-3") is None


# ── tools / CLI through TestHost ──────────────────────────────────────────────


def _route_set():
    return [
        ("ws/2/artist/?" + "", ARTIST_SEARCH_RESPONSE),
        ("ws/2/release/?", RELEASE_SEARCH_RESPONSE),
        ("ws/2/recording/?", RECORDING_SEARCH_RESPONSE),
        (f"ws/2/artist/{MBID_MILES}?", _artist_lookup_response()),
        ("ws/2/release-group/?", RELEASE_GROUP_SEARCH_RESPONSE),
    ]


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set()))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="music-desk") as host:
        status = host.call_tool("music_status", {})
        assert status["rate_limit"]["min_interval_seconds"] == 1.1
        artists = host.call_tool("music_search", {"query": "Miles Davis"})
        assert artists["results"][0]["name"] == "Miles Davis"
        releases = host.call_tool(
            "music_search",
            {"query": "Kind of Blue", "entity": "release", "limit": 2},
        )
        assert releases["results"][0]["artist"] == "Swiss Blues Authority"
        artist = host.call_tool("music_artist", {"mbid": MBID_MILES})
        assert artist["name"] == "Miles Davis"
        assert len(artist["release_groups"]) == 25
        groups = host.call_tool("music_releases", {"query": "Kind of Blue"})
        assert groups["results"][0]["cover_url"] == COVER_URL
        with pytest.raises(ArgumentError):
            host.call_tool("music_search", {"query": "x", "entity": "album"})
        with pytest.raises(ArgumentError):
            host.call_tool("music_search", {"query": "x", "limit": "three"})
        with pytest.raises(ArgumentError):
            host.call_tool("music_artist", {})
        bad_mbid = host.call_tool("music_artist", {"mbid": "not-a-uuid"})
        assert isinstance(bad_mbid, ToolError)
        assert bad_mbid.details["reason"] == "invalid_mbid"


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set()))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="music-desk") as host:
        root = host.run_command("music", {})
        assert root.status == 0 and "Usage:" in root.text
        status_json = host.run_command("music status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["verified_on"] == "2027-01-02"
        status_text = host.run_command("music status", {})
        assert "Music desk" in status_text.text
        search_json = host.run_command(
            "music search", {"query": "Miles Davis", "json": True}
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["results"][0]["name"] == "Miles Davis"
        search_text = host.run_command("music search", {"query": "Miles Davis"})
        assert "Miles Davis" in search_text.text
        assert "mbid" in search_text.text
        release_text = host.run_command(
            "music search",
            {"query": "Kind of Blue", "entity": "release", "limit": 2},
        )
        assert "release" in release_text.text and "Swiss Blues Authority" in release_text.text
        artist_json = host.run_command(
            "music artist", {"mbid": MBID_MILES, "json": True}
        )
        assert artist_json.status == 0
        assert json.loads(artist_json.text)["name"] == "Miles Davis"
        artist_text = host.run_command("music artist", {"mbid": MBID_MILES})
        assert "Miles Davis" in artist_text.text
        assert "cover: https://coverartarchive.org/release-group/" in artist_text.text
        releases_json = host.run_command(
            "music releases", {"query": "Kind of Blue", "json": True}
        )
        assert releases_json.status == 0
        assert json.loads(releases_json.text)["results"][0]["cover_url"] == COVER_URL
        releases_text = host.run_command(
            "music releases", {"query": "Kind of Blue"}
        )
        assert "Kind of Blue" in releases_text.text
        assert COVER_URL in releases_text.text
        failed_mbid = host.run_command("music artist", {"mbid": "nope"})
        assert failed_mbid.status == 1 and failed_mbid.text.startswith("✗")
        failed_entity = host.run_command(
            "music search", {"query": "x", "entity": "album"}
        )
        assert failed_entity.status == 1 and failed_entity.text.startswith("✗")
        failed_query = host.run_command("music releases", {"query": "   "})
        assert failed_query.status == 1 and failed_query.text.startswith("✗")
