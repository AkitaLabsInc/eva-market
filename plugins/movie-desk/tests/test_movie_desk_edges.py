"""Movie Desk edges: transport, redaction, validation and normalization helpers (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from movie_desk_fixtures import (
    FakeResponse,
    MOVIE_DETAIL_PAYLOAD,
    MOVIE_SEARCH_PAYLOAD,
    OMDB_PAYLOAD,
    OMDB_SECRET,
    SECRET,
    TRENDING_ALL_PAYLOAD,
    TV_DETAIL_PAYLOAD,
    TV_SEARCH_PAYLOAD,
    _cli_handler,
    _fetcher,
    _services,
)
from movie_desk_test_support import load_package, submodule


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_urlopen_capture_for_tmdb_and_omdb(tmp_path, monkeypatch):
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
        url = request.full_url
        if "/search/movie" in url:
            return FakeResponse(MOVIE_SEARCH_PAYLOAD)
        if "/search/tv" in url:
            return FakeResponse(TV_SEARCH_PAYLOAD)
        if "/movie/27205" in url:
            return FakeResponse(MOVIE_DETAIL_PAYLOAD)
        if "/tv/1396" in url:
            return FakeResponse(TV_DETAIL_PAYLOAD)
        if "/trending/" in url:
            return FakeResponse(TRENDING_ALL_PAYLOAD)
        if "omdbapi.com" in url:
            return FakeResponse(OMDB_PAYLOAD)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.MovieDeskStore(
        _services(
            tmp_path,
            tmdb_api_key=SECRET,
            omdb_api_key=OMDB_SECRET,
            request_timeout_seconds=11,
        )
    )
    searched = store.search(query="Inception", year=2010, limit=2)
    detailed = store.detail(tmdb_id=27205)
    tv = store.detail(tmdb_id=1396, media_type="tv")
    trending = store.trending(media="movie", window="day", limit=2)
    rated = store.ratings(title="Inception", year=2010)

    assert searched["count"] == 2 and detailed["tmdb_id"] == 27205
    assert tv["result"]["title"] == "Breaking Bad" and trending["count"] == 2
    assert rated["ratings"]["title"] == "Inception"

    assert len(captured) == 5
    for entry in captured:
        assert entry["headers"]["user-agent"].startswith("EvaMovieDesk/0.1")
        assert entry["headers"]["accept"] == "application/json"
        assert entry["timeout"] == 11.0
        assert entry["method"] == "GET"

    movie_search = urllib.parse.urlsplit(captured[0]["url"])
    assert movie_search.scheme == "https" and movie_search.netloc == "api.themoviedb.org"
    assert movie_search.path == "/3/search/movie"
    query = _query(captured[0]["url"])
    assert query["api_key"] == [SECRET]
    assert query["query"] == ["Inception"]
    assert query["year"] == ["2010"]
    assert query["include_adult"] == ["false"]
    assert query["page"] == ["1"]

    assert urllib.parse.urlsplit(captured[1]["url"]).path == "/3/movie/27205"
    assert _query(captured[1]["url"])["append_to_response"] == [
        "credits,external_ids,recommendations"
    ]
    assert urllib.parse.urlsplit(captured[2]["url"]).path == "/3/tv/1396"
    assert urllib.parse.urlsplit(captured[3]["url"]).path == "/3/trending/movie/day"
    assert _query(captured[3]["url"]) == {"api_key": [SECRET]}

    omdb = urllib.parse.urlsplit(captured[4]["url"])
    assert omdb.scheme == "https" and omdb.netloc == "www.omdbapi.com"
    assert omdb.path == "/"
    omdb_query = _query(captured[4]["url"])
    assert omdb_query["apikey"] == [OMDB_SECRET]
    assert omdb_query["t"] == ["Inception"]
    assert omdb_query["y"] == ["2010"]
    assert omdb_query["plot"] == ["short"]
    assert omdb_query["r"] == ["json"]

    for payload in (searched, detailed, tv, trending, rated):
        dumped = json.dumps(payload)
        assert SECRET not in dumped and OMDB_SECRET not in dumped


def test_http_errors_redact_keys_and_urls(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(
        tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET
    )
    store = store_mod.MovieDeskStore(services)

    for code in (400, 401, 403, 404, 429, 500):
        def fake_urlopen(request, timeout=None, c=code):
            raise urllib.error.HTTPError(
                request.full_url, c, "Error", {}, io.BytesIO(b'{"error":"detail"}')
            )

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
        with pytest.raises(store_mod.MovieDeskError) as info:
            store.search(query="Inception")
        message = str(info.value)
        assert info.value.reason == "http"
        assert info.value.status == code
        assert f"HTTP {code}" in message
        assert SECRET not in message
        assert "api.themoviedb.org" not in message
        assert "api_key=" not in message
        assert "detail" not in message
        if code in (401, 403):
            assert "API key" in message
        if code == 429:
            assert "rate limited" in message
        if code == 400:
            assert "rejected" in message

    for code in (400, 401, 403, 404, 429, 500):
        def fake_urlopen(request, timeout=None, c=code):
            raise urllib.error.HTTPError(
                request.full_url, c, "Error", {}, io.BytesIO(b'{"Error":"detail"}')
            )

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
        with pytest.raises(store_mod.MovieDeskError) as info:
            store.ratings(title="Inception")
        message = str(info.value)
        assert info.value.reason == "http"
        assert info.value.status == code
        assert f"HTTP {code}" in message
        assert OMDB_SECRET not in message
        assert "omdbapi.com" not in message
        assert "apikey=" not in message
        assert "detail" not in message
        if code in (401, 403):
            assert "API key" in message
        if code == 429:
            assert "rate limited" in message


def test_network_errors_and_fetcher_redaction(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(
        tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET
    )
    store = store_mod.MovieDeskStore(services)

    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store_mod.MovieDeskError) as info:
        store.search(query="Inception")
    message = str(info.value)
    assert info.value.reason == "network"
    assert "URLError" in message
    assert SECRET not in message and "api.themoviedb.org" not in message

    def fake_timeout(request, timeout=None):
        raise TimeoutError("slow")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_timeout)
    with pytest.raises(store_mod.MovieDeskError) as info:
        store.ratings(title="Inception")
    message = str(info.value)
    assert info.value.reason == "network"
    assert "TimeoutError" in message
    assert OMDB_SECRET not in message and "omdbapi.com" not in message

    def leaky_fetcher(url, headers):
        raise RuntimeError(f"boom {url}")

    leaky = store_mod.MovieDeskStore(services, fetcher=leaky_fetcher)
    with pytest.raises(store_mod.MovieDeskError) as info:
        leaky.search(query="Inception")
    message = str(info.value)
    assert info.value.reason == "network"
    assert "RuntimeError" in message
    assert SECRET not in message and "api.themoviedb.org" not in message
    assert "api_key=" not in message

    def tmdb_error_fetcher(url, headers):
        raise store_mod.MovieDeskError(f"leak {SECRET} at {url}", reason="http")

    leaky2 = store_mod.MovieDeskStore(services, fetcher=tmdb_error_fetcher)
    with pytest.raises(store_mod.MovieDeskError) as info:
        leaky2.search(query="Inception")
    message = str(info.value)
    assert info.value.reason == "http"
    assert SECRET not in message
    assert "[redacted]" in message

    def omdb_error_fetcher(url, headers):
        raise store_mod.MovieDeskError(f"leak {OMDB_SECRET} at {url}", reason="http")

    leaky3 = store_mod.MovieDeskStore(services, fetcher=omdb_error_fetcher)
    with pytest.raises(store_mod.MovieDeskError) as info:
        leaky3.ratings(title="Inception")
    message = str(info.value)
    assert info.value.reason == "http"
    assert OMDB_SECRET not in message
    assert "[redacted]" in message


def test_bad_json_too_large_and_odd_shapes(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(
        tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET
    )
    store = store_mod.MovieDeskStore(services)

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"not json"),
    )
    with pytest.raises(store_mod.MovieDeskError) as info:
        store.search(query="Inception")
    assert info.value.reason == "bad_upstream_response"
    assert SECRET not in str(info.value)

    with pytest.raises(store_mod.MovieDeskError) as info:
        store.ratings(title="Inception")
    assert info.value.reason == "bad_upstream_response"
    assert OMDB_SECRET not in str(info.value)

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * 500),
    )
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    with pytest.raises(store_mod.MovieDeskError) as info:
        store.search(query="Inception")
    assert info.value.reason == "too_large"
    assert SECRET not in str(info.value)

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse([1, 2, 3]),
    )
    with pytest.raises(store_mod.MovieDeskError) as info:
        store.search(query="Inception")
    assert info.value.reason == "bad_upstream_response"

    with pytest.raises(store_mod.MovieDeskError) as info:
        store.ratings(title="Inception")
    assert info.value.reason == "bad_upstream_response"


def test_validation_matrix_without_network(tmp_path):
    store_mod = submodule("store")
    calls = []

    def no_fetch(url, headers):
        calls.append(url)
        if "/search/" in url:
            return {"page": 1, "results": [], "total_results": 0}
        return {"id": 27205, "title": "Inception"}

    services = _services(
        tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET
    )
    store = store_mod.MovieDeskStore(services, fetcher=no_fetch)

    for kwargs in (
        {"query": None},
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 201},
        {"query": "bad\nquery"},
        {"query": 123},
        {"query": "Inception", "media": "person"},
        {"query": "Inception", "year": 1869},
        {"query": "Inception", "year": 2101},
        {"query": "Inception", "year": "abc"},
        {"query": "Inception", "year": 2010.5},
        {"query": "Inception", "year": True},
        {"query": "Inception", "limit": 0},
        {"query": "Inception", "limit": 21},
        {"query": "Inception", "limit": "many"},
        {"query": "Inception", "limit": True},
        {"query": "Inception", "limit": 2.5},
    ):
        with pytest.raises(store_mod.MovieDeskError) as info:
            store.search(**kwargs)
        assert info.value.reason == "invalid_arguments", kwargs

    # Boundary values are accepted (and hit the injected fetcher once each).
    for kwargs in (
        {"query": "a" * 200, "year": 1870, "limit": 1},
        {"query": "Inception", "year": 2100, "limit": 20},
    ):
        result = store.search(**kwargs)
        assert result["count"] == 0
    assert len(calls) == 2

    for kwargs in (
        {},
        {"tmdb_id": 0},
        {"tmdb_id": -3},
        {"tmdb_id": "abc"},
        {"tmdb_id": 550, "media_type": "all"},
        {"tmdb_id": 550, "query": "x" * 201},
        {"tmdb_id": 550, "query": "bad\x00query"},
    ):
        with pytest.raises(store_mod.MovieDeskError) as info:
            store.detail(**kwargs)
        assert info.value.reason == "invalid_arguments", kwargs

    for kwargs in (
        {"media": "person"},
        {"media": "tv", "window": "month"},
        {"limit": 0},
        {"limit": 21},
    ):
        with pytest.raises(store_mod.MovieDeskError) as info:
            store.trending(**kwargs)
        assert info.value.reason == "invalid_arguments", kwargs

    # Numeric strings from CLI-style callers are accepted.
    calls.clear()
    try:
        store.detail(tmdb_id="27205")
    except AssertionError:
        pass
    assert len(calls) == 1


def test_tmdb_normalization_helpers_edges():
    store_mod = submodule("store")

    long_overview = " ".join(["word"] * 120)
    item = store_mod.normalize_tmdb_item(
        {
            "id": "42",
            "name": "Show",
            "original_name": "Original Show",
            "first_air_date": "2024-02-01",
            "overview": long_overview,
            "poster_path": "/abc.jpg",
            "vote_average": "7.5",
            "popularity": "12.25",
        },
        "tv",
    )
    assert item["tmdb_id"] == 42
    assert item["media_type"] == "tv"
    assert item["title"] == "Show"
    assert item["original_title"] == "Original Show"
    assert item["year"] == 2024
    assert item["overview_short"].endswith("…")
    assert len(item["overview_short"]) <= store_mod.SHORT_OVERVIEW_CHARS + 1
    assert item["poster_url"] == "https://image.tmdb.org/t/p/w500/abc.jpg"
    assert item["vote_average"] == 7.5 and item["popularity"] == 12.25

    assert store_mod.normalize_tmdb_item({"title": "No id"}, "movie") is None
    assert store_mod.normalize_tmdb_item({"id": 1}, "movie") is None
    assert store_mod.normalize_tmdb_item(["junk"], "movie") is None
    assert store_mod.normalize_tmdb_item({"id": 1, "name": "Person", "media_type": "person"}) is None
    assert (
        store_mod.normalize_tmdb_item({"id": 1, "media_type": "movie"}) is None
    )

    for bad_path in (
        "javascript:alert(1)",
        "//evil.example/x.jpg",
        "abc.jpg",
        "http://evil.example/x.jpg",
        "/a/../b.jpg",
        "/has space.jpg",
        "",
        None,
        123,
    ):
        assert store_mod._tmdb_image(bad_path, "w500") is None

    minimal = store_mod.normalize_tmdb_detail({"id": 7, "title": "Solo"}, "movie", 7)
    assert minimal["title"] == "Solo"
    assert minimal["original_title"] == "Solo"
    assert minimal["genres"] == []
    assert minimal["runtime"] is None
    assert minimal["release_date"] is None
    assert minimal["vote_average"] == 0.0
    assert minimal["vote_count"] == 0
    assert minimal["poster_url"] is None
    assert minimal["backdrop_url"] is None
    assert minimal["homepage"] is None
    assert minimal["imdb_id"] is None
    assert minimal["cast_top"] == []
    assert minimal["directors"] == []

    fallback_title = store_mod.normalize_tmdb_detail(
        {
            "id": 8,
            "original_title": "Original Only",
            "imdb_id": "not-an-imdb-id",
            "homepage": "javascript:alert(1)",
            "release_date": "2010-01-01",
        },
        "movie",
        8,
    )
    assert fallback_title["title"] == "Original Only"
    assert fallback_title["imdb_id"] is None
    assert fallback_title["homepage"] is None

    with pytest.raises(store_mod.MovieDeskError) as info:
        store_mod.normalize_tmdb_detail({"id": 9}, "movie", 9)
    assert info.value.reason == "bad_upstream_response"

    tv = store_mod.normalize_tmdb_detail(
        {
            "id": 10,
            "name": "TV",
            "runtime": 30,
            "seasons": [None, {"season_number": "2", "name": "Two", "episode_count": "x"}],
        },
        "tv",
        10,
    )
    assert tv["runtime"] == 30
    assert tv["seasons"] == [
        {
            "season_number": 2,
            "name": "Two",
            "episode_count": None,
            "air_date": None,
            "poster_url": None,
        }
    ]


def test_omdb_normalization_helpers_edges():
    store_mod = submodule("store")
    kwargs = {
        "lookup_by": "title",
        "query_title": "Inception",
        "query_imdb_id": None,
        "query_year": None,
    }

    no_ratings = store_mod.normalize_omdb_ratings(
        {
            "Response": "True",
            "Title": "Older Film",
            "Year": "1999",
            "Genre": "Drama",
            "Actors": "One Actor",
            "imdbRating": "7.1",
            "imdbVotes": "1,234",
            "imdbID": "TT0137523",
            "Metascore": "66",
            "Response2": "ignored",
            "Ratings": [],
        },
        **kwargs,
    )
    assert no_ratings["year"] == 1999
    assert no_ratings["genres"] == ["Drama"]
    assert no_ratings["actors"] == ["One Actor"]
    assert no_ratings["imdb_rating"] == 7.1
    assert no_ratings["imdb_votes"] == 1234
    assert no_ratings["rotten_tomatoes"] is None
    assert no_ratings["metacritic"] == 66
    assert no_ratings["imdb_id"] == "tt0137523"

    fallback_rating = store_mod.normalize_omdb_ratings(
        {
            "Response": "True",
            "Title": "Fallback",
            "Year": "N/A",
            "imdbRating": "N/A",
            "Ratings": [
                {"Source": "Internet Movie Database", "Value": "6.4/10"},
                {"Source": "rotten tomatoes", "Value": "55%"},
                {"Source": "Metacritic", "Value": "N/A"},
            ],
        },
        **kwargs,
    )
    assert fallback_rating["year"] is None
    assert fallback_rating["imdb_rating"] == 6.4
    assert fallback_rating["rotten_tomatoes"] == 55
    assert fallback_rating["metacritic"] is None

    with pytest.raises(store_mod.MovieDeskError) as info:
        store_mod.normalize_omdb_ratings(
            {"Response": "False", "Error": "Movie not found!"}, **kwargs
        )
    assert info.value.reason == "not_found"
    with pytest.raises(store_mod.MovieDeskError) as info:
        store_mod.normalize_omdb_ratings(
            {"Response": "False", "Error": "Invalid API key!"}, **kwargs
        )
    assert info.value.reason == "http"
    assert "API key" in str(info.value)

    for payload in (None, "text", []):
        with pytest.raises(store_mod.MovieDeskError) as info:
            store_mod.normalize_omdb_ratings(payload, **kwargs)
        assert info.value.reason == "bad_upstream_response"


def test_tool_boundaries_convert_unexpected_errors(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(
        tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET
    )

    def boom(request, timeout=None):
        raise RuntimeError(f"boom {request.full_url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", boom)

    for result in (
        tools_mod.search(services, tools_mod.SearchParams(query="Inception")),
        tools_mod.detail(services, tools_mod.DetailParams(tmdb_id=27205)),
        tools_mod.trending(services, tools_mod.TrendingParams()),
        tools_mod.ratings(services, tools_mod.RatingsParams(title="Inception")),
    ):
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "error"
        assert "RuntimeError" in result.message
        assert SECRET not in result.message and OMDB_SECRET not in result.message
        assert "api_key=" not in result.message and "apikey=" not in result.message


def test_cli_unexpected_error_boundary(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    cli_mod = submodule("cli")
    services = _services(
        tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET
    )
    ctx = CliContext(plugin_id="movie-desk", services=services)

    def boom(request, timeout=None):
        raise RuntimeError(f"boom {request.full_url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", boom)

    search = _cli_handler(module, "movie search")(ctx, {"query": "Inception"})
    assert search.status == 1
    assert search.text.startswith("✗")
    assert "RuntimeError" in search.text
    assert SECRET not in search.text

    ratings = _cli_handler(module, "movie ratings")(ctx, {"title": "Inception"})
    assert ratings.status == 1 and ratings.text.startswith("✗")
    assert "RuntimeError" in ratings.text
    assert OMDB_SECRET not in ratings.text

    # _format_* smoke checks through the standard output path.
    assert "Movie Desk" in cli_mod._format_status(
        store_mod.MovieDeskStore(services).status()
    )
