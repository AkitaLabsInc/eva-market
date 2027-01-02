"""Movie Desk: manifest, status, search, detail, trending, ratings and CLI (offline)."""
from __future__ import annotations

import json
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from movie_desk_fixtures import (
    MOVIE_DETAIL_NO_IMDB_PAYLOAD,
    MOVIE_DETAIL_PAYLOAD,
    MOVIE_SEARCH_PAYLOAD,
    NOW,
    OMDB_ENV_SECRET,
    OMDB_MINIMAL_PAYLOAD,
    OMDB_PAYLOAD,
    OMDB_SECRET,
    SECRET,
    ENV_SECRET,
    TRENDING_ALL_PAYLOAD,
    TV_DETAIL_PAYLOAD,
    TV_SEARCH_PAYLOAD,
    FakeResponse,
    _cli_handler,
    _fetcher,
    _services,
)
from movie_desk_test_support import ROOT, load_package, submodule


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def test_manifest_tools_cli_and_files():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "movie_detail",
        "movie_ratings",
        "movie_search",
        "movie_status",
        "movie_trending",
    ]
    assert module.TOOLSET == "movie-desk"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: movie-desk" in text
    assert "label: Movie Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in ("tmdb_api_key", "omdb_api_key", "request_timeout_seconds"):
        assert f"  {key}:" in text
    assert "env: TMDB_API_KEY" in text and "env: OMDB_API_KEY" in text
    assert "name: TMDB_API_KEY" in text and "name: OMDB_API_KEY" in text
    assert "type: secret" in text
    assert "not endorsed or certified by TMDB" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "movie",
        "movie detail",
        "movie ratings",
        "movie search",
        "movie status",
        "movie trending",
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
    assert (ROOT / "tests" / "movie_desk_test_support.py").is_file()


def test_status_no_keys_endpoints_limits_and_notes(tmp_path):
    store_mod = submodule("store")
    result = store_mod.MovieDeskStore(_services(tmp_path)).status()

    assert result["ok"] is True
    assert result["plugin"] == "movie-desk"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "movie-desk"
    assert result["tools"] == [
        "movie_status",
        "movie_search",
        "movie_detail",
        "movie_trending",
        "movie_ratings",
    ]
    assert result["tmdb_configured"] is False
    assert result["tmdb_key_source"] == "none"
    assert result["omdb_configured"] is False
    assert result["omdb_key_source"] == "none"
    assert result["providers"]["tmdb"]["requires_key"] is True
    assert result["providers"]["omdb"]["optional"] is True
    assert result["providers"]["tmdb"]["base_url"] == "https://api.themoviedb.org/3/"
    assert (
        result["providers"]["tmdb"]["key_signup_url"]
        == "https://www.themoviedb.org/settings/api"
    )

    endpoints = result["endpoints"]
    assert endpoints["tmdb_search_movie"] == "https://api.themoviedb.org/3/search/movie"
    assert endpoints["tmdb_search_tv"] == "https://api.themoviedb.org/3/search/tv"
    assert "/movie/{tmdb_id}" in endpoints["tmdb_movie_detail"]
    assert "append_to_response=credits,external_ids,recommendations" in endpoints[
        "tmdb_movie_detail"
    ]
    assert "/tv/{tmdb_id}" in endpoints["tmdb_tv_detail"]
    assert endpoints["tmdb_trending"] == (
        "https://api.themoviedb.org/3/trending/{media}/{window}"
    )
    assert endpoints["omdb_lookup"].startswith("https://www.omdbapi.com/?apikey=")
    assert "plot=short" in endpoints["omdb_lookup"]

    assert result["settings"] == {"request_timeout_seconds": 15}
    assert result["timeout_seconds"] == 15
    assert result["limits"]["search_limit_default"] == 10
    assert result["limits"]["search_limit_max"] == 20
    assert result["limits"]["trending_limit_default"] == 10
    assert result["limits"]["trending_limit_max"] == 20
    assert result["limits"]["tmdb_page_size"] == 20
    assert result["limits"]["query_max_chars"] == 200
    assert result["limits"]["year_min"] == 1870
    assert result["limits"]["year_max"] == 2100
    assert result["attribution"] == (
        "This product uses the TMDB API but is not endorsed or certified by TMDB."
    )
    assert "OMDb" in result["omdb_attribution"]
    assert result["terms_urls"]["tmdb"].endswith("/api/terms-of-use")
    notes = " ".join(result["notes"])
    assert "HTTP 401" in notes and "2027-01-02" in notes
    assert "six months" in notes
    assert "not endorsed or certified by TMDB" in notes
    assert "image.tmdb.org" in notes
    assert "never downloads" in notes


def test_status_key_sources_precedence_and_no_secret_leak(tmp_path, monkeypatch):
    store_mod = submodule("store")

    from_settings = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET)
    ).status()
    assert from_settings["tmdb_configured"] is True
    assert from_settings["tmdb_key_source"] == "settings"
    assert from_settings["omdb_configured"] is True
    assert from_settings["omdb_key_source"] == "settings"
    dumped = json.dumps(from_settings)
    assert SECRET not in dumped and OMDB_SECRET not in dumped

    monkeypatch.setenv("TMDB_API_KEY", ENV_SECRET)
    monkeypatch.setenv("OMDB_API_KEY", OMDB_ENV_SECRET)
    from_env = store_mod.MovieDeskStore(_services(tmp_path)).status()
    assert from_env["tmdb_configured"] is True
    assert from_env["tmdb_key_source"] == "env"
    assert from_env["omdb_configured"] is True
    assert from_env["omdb_key_source"] == "env"
    dumped = json.dumps(from_env)
    assert ENV_SECRET not in dumped and OMDB_ENV_SECRET not in dumped

    both = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET, omdb_api_key=OMDB_SECRET)
    ).status()
    assert both["tmdb_key_source"] == "settings"
    assert both["omdb_key_source"] == "settings"
    dumped = json.dumps(both)
    for value in (SECRET, OMDB_SECRET, ENV_SECRET, OMDB_ENV_SECRET):
        assert value not in dumped

    blank_setting = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key="", omdb_api_key="  ")
    ).status()
    assert blank_setting["tmdb_key_source"] == "env"
    assert blank_setting["omdb_key_source"] == "env"


def test_status_timeout_clamping(tmp_path):
    store_mod = submodule("store")
    cases = [
        (30, 30),
        (999, 120),
        (0, 1),
        (-5, 1),
        ("not-a-number", 15),
        (True, 15),
        (15.5, 15),
    ]
    for raw, expected in cases:
        result = store_mod.MovieDeskStore(
            _services(tmp_path, request_timeout_seconds=raw)
        ).status()
        assert result["timeout_seconds"] == expected
        assert result["settings"]["request_timeout_seconds"] == expected


def test_missing_keys_return_toolerror(tmp_path):
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    for result in (
        tools_mod.search(services, tools_mod.SearchParams(query="Inception")),
        tools_mod.detail(services, tools_mod.DetailParams(tmdb_id=27205)),
        tools_mod.detail(services, tools_mod.DetailParams(query="Inception")),
        tools_mod.trending(services, tools_mod.TrendingParams()),
    ):
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "missing_api_key"
        assert "tmdb_api_key" in result.message
        assert "TMDB_API_KEY" in result.message

    rated = tools_mod.ratings(services, tools_mod.RatingsParams(title="Inception"))
    assert isinstance(rated, ToolError)
    assert rated.details["reason"] == "missing_api_key"
    assert "omdb_api_key" in rated.message
    assert "OMDB_API_KEY" in rated.message

    # An OMDb key alone does not enable TMDB tools, and vice versa.
    omdb_only = _services(tmp_path, omdb_api_key=OMDB_SECRET)
    search = tools_mod.search(omdb_only, tools_mod.SearchParams(query="Inception"))
    assert isinstance(search, ToolError) and search.details["reason"] == "missing_api_key"

    tmdb_only = _services(tmp_path, tmdb_api_key=SECRET)
    ratings = tools_mod.ratings(tmdb_only, tools_mod.RatingsParams(title="Inception"))
    assert isinstance(ratings, ToolError)
    assert ratings.details["reason"] == "missing_api_key"

    status = tools_mod.status(omdb_only)
    assert isinstance(status, dict) and status["ok"] is True


def test_search_movie_and_tv_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("/search/movie", MOVIE_SEARCH_PAYLOAD),
            ("/search/tv", TV_SEARCH_PAYLOAD),
        ]
    )
    store = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET),
        fetcher=fetch,
        clock=lambda: NOW,
    )

    result = store.search(query="  Inception  ", year=2010, media="movie", limit=1)
    assert result["ok"] is True and result["source"] == "tmdb"
    assert result["media_type"] == "movie"
    assert result["query"] == {
        "query": "Inception",
        "year": 2010,
        "media": "movie",
        "limit": 1,
    }
    assert result["count"] == 1
    assert result["returned_by_api"] == 4
    assert result["total_results"] == 3
    assert result["skipped"] == 0
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "not endorsed or certified by TMDB" in result["attribution"]

    url = calls[0]["url"]
    parts = urllib.parse.urlsplit(url)
    assert parts.netloc == "api.themoviedb.org"
    assert parts.path == "/3/search/movie"
    query = _query(url)
    assert query["api_key"] == [SECRET]
    assert query["query"] == ["Inception"]
    assert query["year"] == ["2010"]
    assert "first_air_date_year" not in query
    assert query["include_adult"] == ["false"]
    assert query["page"] == ["1"]

    first = result["results"][0]
    assert first == {
        "tmdb_id": 27205,
        "media_type": "movie",
        "title": "Inception",
        "original_title": "Inception",
        "year": 2010,
        "overview_short": (
            "A thief who steals corporate secrets through the use of dream-sharing "
            "technology is given the inverse task of planting an idea."
        ),
        "poster_url": (
            "https://image.tmdb.org/t/p/w500/oYuLEt3zVCKq57qu2F8dT7NIa6f.jpg"
        ),
        "vote_average": 8.4,
        "popularity": 120.5,
    }

    tv = store.search(query="Breaking Bad", year=2020, media="tv", limit=5)
    assert tv["media_type"] == "tv"
    assert tv["count"] == 2
    assert tv["returned_by_api"] == 3
    assert tv["skipped"] == 1
    assert tv["total_results"] == 2
    tv_query = _query(calls[1]["url"])
    assert urllib.parse.urlsplit(calls[1]["url"]).path == "/3/search/tv"
    assert tv_query["first_air_date_year"] == ["2020"]
    assert "year" not in tv_query
    assert tv_query["api_key"] == [SECRET]
    assert tv["results"][0] == {
        "tmdb_id": 1396,
        "media_type": "tv",
        "title": "Breaking Bad",
        "original_title": "Breaking Bad",
        "year": 2008,
        "overview_short": (
            "A chemistry teacher turns to manufacturing methamphetamine."
        ),
        "poster_url": (
            "https://image.tmdb.org/t/p/w500/ggFHVNu6YYI5L9pCfOacjizRGt.jpg"
        ),
        "vote_average": 8.9,
        "popularity": 250.75,
    }
    assert tv["results"][1]["original_title"] is None
    assert tv["results"][1]["year"] == 2015

    all_movies = store.search(query="Inception", limit=None)
    assert all_movies["count"] == 2
    assert all_movies["skipped"] == 2
    assert all_movies["query"]["limit"] == 10
    assert "year" not in _query(calls[2]["url"])


def test_search_handles_empty_and_malformed_payloads(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, tmdb_api_key=SECRET)

    empty_fetch, _ = _fetcher(
        [("/search/movie", {"page": 1, "results": [], "total_results": 0})]
    )
    empty = store_mod.MovieDeskStore(services, fetcher=empty_fetch).search(
        query="Nothing"
    )
    assert empty["ok"] is True
    assert empty["count"] == 0 and empty["results"] == []
    assert empty["total_results"] == 0
    assert "note" in empty and empty["note"]

    bad_fetch, _ = _fetcher([("/search/movie", {"page": 1})])
    with pytest.raises(store_mod.MovieDeskError) as info:
        store_mod.MovieDeskStore(services, fetcher=bad_fetch).search(query="Inception")
    assert info.value.reason == "bad_upstream_response"

    list_fetch, _ = _fetcher([("/search/movie", [1, 2, 3])])
    with pytest.raises(store_mod.MovieDeskError) as info:
        store_mod.MovieDeskStore(services, fetcher=list_fetch).search(query="Inception")
    assert info.value.reason == "bad_upstream_response"

    weird_fetch, _ = _fetcher(
        [
            (
                "/search/movie",
                {"results": [None, {"id": "x"}, {"id": 1}, {"id": 2, "title": "Ok"}]},
            )
        ]
    )
    weird = store_mod.MovieDeskStore(services, fetcher=weird_fetch).search(query="Ok")
    assert weird["count"] == 1
    assert weird["skipped"] == 3
    assert weird["results"][0]["tmdb_id"] == 2


def test_detail_movie_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher([("/movie/27205", MOVIE_DETAIL_PAYLOAD)])
    store = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET),
        fetcher=fetch,
        clock=lambda: NOW,
    )
    result = store.detail(tmdb_id=27205, media_type="movie")

    assert result["ok"] is True and result["source"] == "tmdb"
    assert result["media_type"] == "movie"
    assert result["tmdb_id"] == 27205
    assert result["resolved_from_query"] is None
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "not endorsed or certified by TMDB" in result["attribution"]

    url = calls[0]["url"]
    assert urllib.parse.urlsplit(url).path == "/3/movie/27205"
    query = _query(url)
    assert query["api_key"] == [SECRET]
    assert query["append_to_response"] == ["credits,external_ids,recommendations"]

    detail = result["result"]
    assert detail["tmdb_id"] == 27205
    assert detail["media_type"] == "movie"
    assert detail["title"] == "Inception"
    assert detail["original_title"] == "Inception"
    assert detail["tagline"] == "Your mind is the scene of the crime."
    assert detail["overview"].startswith("A thief who steals corporate secrets")
    assert detail["genres"] == ["Action", "Science Fiction", "Thriller"]
    assert detail["runtime"] == 148
    assert detail["release_date"] == "2010-07-16"
    assert "first_air_date" not in detail
    assert detail["status"] == "Released"
    assert detail["vote_average"] == 8.4
    assert detail["vote_count"] == 35000
    assert detail["poster_url"] == (
        "https://image.tmdb.org/t/p/w500/oYuLEt3zVCKq57qu2F8dT7NIa6f.jpg"
    )
    assert detail["backdrop_url"] == (
        "https://image.tmdb.org/t/p/w780/8ZTVqvKDQ8emSGUEMjsS4yHAwrp.jpg"
    )
    assert detail["homepage"] == "https://www.inceptionmovie.com/"
    assert detail["imdb_id"] == "tt1375666"
    assert detail["cast_top"][0] == {
        "name": "Leonardo DiCaprio",
        "character": "Dom Cobb",
    }
    assert len(detail["cast_top"]) == 5
    assert detail["cast_top"][-1]["name"] == "Ken Watanabe"
    assert detail["directors"] == ["Christopher Nolan"]
    assert "creators" not in detail and "seasons" not in detail
    assert "recommendations" not in detail


def test_detail_imdb_fallback_and_tv_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("/movie/27205", MOVIE_DETAIL_NO_IMDB_PAYLOAD),
            ("/tv/1396", TV_DETAIL_PAYLOAD),
        ]
    )
    store = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET), fetcher=fetch
    )

    movie = store.detail(tmdb_id=27205)
    assert movie["result"]["imdb_id"] == "tt1375666"
    assert movie["result"]["directors"] == []
    assert movie["result"]["cast_top"][0]["name"] == "Leonardo DiCaprio"

    tv = store.detail(tmdb_id=1396, media_type="tv")
    assert urllib.parse.urlsplit(calls[1]["url"]).path == "/3/tv/1396"
    assert _query(calls[1]["url"])["append_to_response"] == [
        "credits,external_ids,recommendations"
    ]
    detail = tv["result"]
    assert tv["media_type"] == "tv" and tv["tmdb_id"] == 1396
    assert detail["title"] == "Breaking Bad"
    assert detail["original_title"] == "Breaking Bad"
    assert detail["tagline"] == "Remember my name."
    assert detail["genres"] == ["Drama", "Crime"]
    assert detail["runtime"] == 47
    assert detail["first_air_date"] == "2008-01-20"
    assert "release_date" not in detail
    assert detail["status"] == "Ended"
    assert detail["vote_average"] == 8.9
    assert detail["vote_count"] == 12000
    assert detail["poster_url"] == (
        "https://image.tmdb.org/t/p/w500/ggFHVNu6YYI5L9pCfOacjizRGt.jpg"
    )
    assert detail["backdrop_url"] == (
        "https://image.tmdb.org/t/p/w780/tsRy63Mu5cu8etL1X7ZLyf7UP1M.jpg"
    )
    assert detail["homepage"] == "https://www.amc.com/shows/breaking-bad"
    assert detail["imdb_id"] == "tt0903747"
    assert detail["cast_top"] == [
        {"name": "Bryan Cranston", "character": "Walter White"},
        {"name": "Aaron Paul", "character": "Jesse Pinkman"},
    ]
    assert detail["creators"] == ["Vince Gilligan"]
    assert "directors" not in detail
    assert detail["seasons"] == [
        {
            "season_number": 1,
            "name": "Season 1",
            "episode_count": 7,
            "air_date": "2008-01-20",
            "poster_url": (
                "https://image.tmdb.org/t/p/w342/1BP4xYv9ZG4ZVHkL7ocOziBbSYH.jpg"
            ),
        },
        {
            "season_number": 2,
            "name": "Season 2",
            "episode_count": 13,
            "air_date": "2009-03-08",
            "poster_url": None,
        },
    ]


def test_detail_query_resolution_and_precedence(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("/search/movie", MOVIE_SEARCH_PAYLOAD),
            ("/search/tv", TV_SEARCH_PAYLOAD),
            ("/movie/27205", MOVIE_DETAIL_PAYLOAD),
            ("/tv/1396", TV_DETAIL_PAYLOAD),
        ]
    )
    store = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET), fetcher=fetch
    )

    resolved = store.detail(query="  Inception  ", media_type="movie")
    assert resolved["resolved_from_query"] == "Inception"
    assert resolved["result"]["title"] == "Inception"
    assert len(calls) == 2
    assert urllib.parse.urlsplit(calls[0]["url"]).path == "/3/search/movie"
    assert _query(calls[0]["url"])["query"] == ["Inception"]
    assert urllib.parse.urlsplit(calls[1]["url"]).path == "/3/movie/27205"

    tv_resolved = store.detail(query="Breaking Bad", media_type="tv")
    assert tv_resolved["resolved_from_query"] == "Breaking Bad"
    assert tv_resolved["tmdb_id"] == 1396
    assert urllib.parse.urlsplit(calls[2]["url"]).path == "/3/search/tv"
    assert urllib.parse.urlsplit(calls[3]["url"]).path == "/3/tv/1396"

    # tmdb_id takes precedence; query is not used for resolution.
    direct = store.detail(tmdb_id=27205, media_type="movie", query="Ignored")
    assert direct["resolved_from_query"] is None
    assert len(calls) == 5

    empty_fetch, _ = _fetcher(
        [
            (
                "/search/movie",
                {"page": 1, "results": [], "total_results": 0},
            )
        ]
    )
    empty_store = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET), fetcher=empty_fetch
    )
    with pytest.raises(store_mod.MovieDeskError) as info:
        empty_store.detail(query="Not A Real Film")
    assert info.value.reason == "not_found"
    assert "Not A Real Film" in str(info.value)


def test_detail_missing_id_or_query_and_not_found(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, tmdb_api_key=SECRET)
    fetch, _ = _fetcher([("/movie/27205", MOVIE_DETAIL_PAYLOAD)])
    store = store_mod.MovieDeskStore(services, fetcher=fetch)

    with pytest.raises(store_mod.MovieDeskError) as info:
        store.detail()
    assert info.value.reason == "invalid_arguments"

    with pytest.raises(store_mod.MovieDeskError) as info:
        store.detail(tmdb_id=None, query="   ")
    assert info.value.reason == "invalid_arguments"

    def gone(url, headers):
        raise store_mod.MovieDeskError("TMDB: gone", reason="http", status=404)

    gone_store = store_mod.MovieDeskStore(services, fetcher=gone)
    with pytest.raises(store_mod.MovieDeskError) as info:
        gone_store.detail(tmdb_id=999999)
    assert info.value.reason == "not_found"
    assert "999999" in str(info.value)


def test_trending_normalization_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("/trending/all/day", TRENDING_ALL_PAYLOAD),
            ("/trending/movie/week", TRENDING_ALL_PAYLOAD),
        ]
    )
    store = store_mod.MovieDeskStore(
        _services(tmp_path, tmdb_api_key=SECRET),
        fetcher=fetch,
        clock=lambda: NOW,
    )

    result = store.trending(media="all", window="day", limit=5)
    assert result["ok"] is True and result["source"] == "tmdb"
    assert result["media_type"] == "all"
    assert result["query"] == {"media": "all", "window": "day", "limit": 5}
    assert result["count"] == 2
    assert result["returned_by_api"] == 4
    assert result["skipped"] == 2
    assert result["total_results"] == 3
    parts = urllib.parse.urlsplit(calls[0]["url"])
    assert parts.path == "/3/trending/all/day"
    assert _query(calls[0]["url"]) == {"api_key": [SECRET]}
    assert result["results"][0]["tmdb_id"] == 550
    assert result["results"][0]["media_type"] == "movie"
    assert result["results"][0]["title"] == "Fight Club"
    assert result["results"][0]["year"] == 1999
    assert result["results"][1]["media_type"] == "tv"
    assert result["results"][1]["title"] == "Breaking Bad"
    assert result["results"][1]["year"] == 2008

    default = store.trending()
    assert default["query"] == {"media": "movie", "window": "week", "limit": 10}
    assert urllib.parse.urlsplit(calls[1]["url"]).path == "/3/trending/movie/week"

    sliced = store.trending(media="all", window="day", limit=1)
    assert sliced["count"] == 1 and len(sliced["results"]) == 1
    assert sliced["skipped"] == 0

    with pytest.raises(store_mod.MovieDeskError) as info:
        store.trending(media="person")
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.MovieDeskError) as info:
        store.trending(window="month")
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.MovieDeskError) as info:
        store.trending(limit=21)
    assert info.value.reason == "invalid_arguments"


def test_ratings_by_title_and_imdb_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        [
            ("omdbapi.com", OMDB_PAYLOAD),
        ]
    )
    store = store_mod.MovieDeskStore(
        _services(tmp_path, omdb_api_key=OMDB_SECRET),
        fetcher=fetch,
        clock=lambda: NOW,
    )

    result = store.ratings(title="  Inception  ", year=2010)
    assert result["ok"] is True and result["source"] == "omdb"
    assert result["lookup_by"] == "title"
    assert result["query"] == {
        "title": "Inception",
        "imdb_id": None,
        "year": 2010,
    }
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "OMDb" in result["attribution"]

    parts = urllib.parse.urlsplit(calls[0]["url"])
    assert parts.scheme == "https" and parts.netloc == "www.omdbapi.com"
    query = _query(calls[0]["url"])
    assert query["apikey"] == [OMDB_SECRET]
    assert query["t"] == ["Inception"]
    assert query["y"] == ["2010"]
    assert query["plot"] == ["short"]
    assert query["r"] == ["json"]
    assert "i" not in query and "s" not in query

    ratings = result["ratings"]
    assert ratings == {
        "title": "Inception",
        "year": 2010,
        "rated": "PG-13",
        "runtime": "148 min",
        "genres": ["Action", "Adventure", "Sci-Fi"],
        "director": "Christopher Nolan",
        "actors": [
            "Leonardo DiCaprio",
            "Joseph Gordon-Levitt",
            "Elliot Page",
            "Tom Hardy",
        ],
        "imdb_rating": 8.8,
        "imdb_votes": 2456789,
        "rotten_tomatoes": 87,
        "metacritic": 74,
        "plot": (
            "A thief who steals corporate secrets through the use of dream-sharing "
            "technology is given the inverse task of planting an idea."
        ),
        "awards": "Won 4 Oscars. 159 wins & 220 nominations total",
        "imdb_id": "tt1375666",
    }

    by_id = store.ratings(title="Ignored title", imdb_id="TT1375666", year=2010)
    assert by_id["lookup_by"] == "imdb_id"
    assert by_id["query"]["imdb_id"] == "tt1375666"
    id_query = _query(calls[1]["url"])
    assert id_query["i"] == ["tt1375666"]
    assert "t" not in id_query and "y" not in id_query
    assert id_query["plot"] == ["short"]
    assert by_id["ratings"]["title"] == "Inception"


def test_ratings_minimal_fields_and_errors(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, omdb_api_key=OMDB_SECRET)

    minimal_fetch, _ = _fetcher([("omdbapi.com", OMDB_MINIMAL_PAYLOAD)])
    minimal = store_mod.MovieDeskStore(services, fetcher=minimal_fetch).ratings(
        imdb_id="tt1234567"
    )
    assert minimal["lookup_by"] == "imdb_id"
    assert minimal["ratings"] == {
        "title": "Some Series",
        "year": "2010–2015",
        "rated": None,
        "runtime": None,
        "genres": [],
        "director": None,
        "actors": [],
        "imdb_rating": 7.5,
        "imdb_votes": None,
        "rotten_tomatoes": None,
        "metacritic": None,
        "plot": None,
        "awards": None,
        "imdb_id": "tt1234567",
    }

    cases = [
        ({"Response": "False", "Error": "Movie not found!"}, "not_found"),
        ({"Response": "False", "Error": "Incorrect IMDb ID."}, "not_found"),
        ({"Response": "False", "Error": "Invalid API key!"}, "http"),
        ({"Response": "False", "Error": "No API key provided."}, "http"),
        ({"Response": "False", "Error": "Request limit reached!"}, "http"),
        ({"Response": "False", "Error": "Error getting data."}, "bad_upstream_response"),
        ({"Title": "No flag"}, "bad_upstream_response"),
        ({"Response": "True", "Year": "2010"}, "bad_upstream_response"),
        (["not", "a", "dict"], "bad_upstream_response"),
    ]
    for payload, expected in cases:
        bad_fetch, _ = _fetcher([("omdbapi.com", payload)])
        store = store_mod.MovieDeskStore(services, fetcher=bad_fetch)
        with pytest.raises(store_mod.MovieDeskError) as info:
            store.ratings(title="Inception")
        assert info.value.reason == expected
        assert OMDB_SECRET not in str(info.value)


def test_ratings_requires_key_and_valid_arguments(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")

    no_key = store_mod.MovieDeskStore(_services(tmp_path))
    with pytest.raises(store_mod.MovieDeskError) as info:
        no_key.ratings()  # key check comes first
    assert info.value.reason == "missing_api_key"

    fetch, calls = _fetcher([("omdbapi.com", OMDB_PAYLOAD)])
    store = store_mod.MovieDeskStore(
        _services(tmp_path, omdb_api_key=OMDB_SECRET), fetcher=fetch
    )
    invalid_cases = [
        {},
        {"title": "   "},
        {"imdb_id": "1375666"},
        {"imdb_id": "tt123"},
        {"imdb_id": "tt123456789"},
        {"title": 123},
        {"title": "Inception", "year": 3000},
        {"title": "Inception", "year": "abc"},
        {"title": "x" * 201},
    ]
    for kwargs in invalid_cases:
        with pytest.raises(store_mod.MovieDeskError) as info:
            store.ratings(**kwargs)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    tool_result = tools_mod.ratings(
        _services(tmp_path), tools_mod.RatingsParams(title="Inception")
    )
    assert isinstance(tool_result, ToolError)
    assert tool_result.details["reason"] == "missing_api_key"


def test_cli_registration_help_and_error_paths(tmp_path):
    module = load_package()
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="movie-desk", services=services)

    root = _cli_handler(module, "movie")(ctx, {})
    assert root.status == 0
    for command in (
        "eva movie status",
        "eva movie search",
        "eva movie detail",
        "eva movie trending",
        "eva movie ratings",
    ):
        assert command in root.text
    assert "TMDB_API_KEY" in root.text and "OMDB_API_KEY" in root.text

    status = _cli_handler(module, "movie status")(ctx, {})
    assert status.status == 0
    assert "Movie Desk" in status.text
    assert "TMDB key not configured" in status.text
    assert "OMDb key not configured" in status.text
    status_json = json.loads(_cli_handler(module, "movie status")(ctx, {"json": True}).text)
    assert status_json["tmdb_configured"] is False
    assert status_json["omdb_configured"] is False

    search_cmd = _cli_handler(module, "movie search")
    result = search_cmd(ctx, {"query": "Inception"})
    assert result.status == 1 and result.text.startswith("✗")
    assert "TMDB API key not configured" in result.text
    blank = search_cmd(ctx, {"query": "   "})
    assert blank.status == 1 and blank.text.startswith("✗")
    assert "query is required" in blank.text

    detail_cmd = _cli_handler(module, "movie detail")
    no_id = detail_cmd(ctx, {})
    assert no_id.status == 1 and no_id.text.startswith("✗")
    assert "tmdb_id or --query is required" in no_id.text
    no_key_detail = detail_cmd(ctx, {"tmdb_id": 27205})
    assert no_key_detail.status == 1 and no_key_detail.text.startswith("✗")
    assert "TMDB API key not configured" in no_key_detail.text

    trending_cmd = _cli_handler(module, "movie trending")
    no_key_trending = trending_cmd(ctx, {})
    assert no_key_trending.status == 1 and no_key_trending.text.startswith("✗")
    assert "TMDB API key not configured" in no_key_trending.text

    ratings_cmd = _cli_handler(module, "movie ratings")
    no_filter = ratings_cmd(ctx, {})
    assert no_filter.status == 1 and no_filter.text.startswith("✗")
    assert "--title or --imdb-id is required" in no_filter.text
    no_key_ratings = ratings_cmd(ctx, {"title": "Inception"})
    assert no_key_ratings.status == 1 and no_key_ratings.text.startswith("✗")
    assert "OMDb API key not configured" in no_key_ratings.text


def test_testhost_tools_and_cli_end_to_end(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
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
    fake_services = FakeServices(
        profile_home=tmp_path,
        settings={
            "tmdb_api_key": SECRET,
            "omdb_api_key": OMDB_SECRET,
            "request_timeout_seconds": 9,
        },
    )
    with TestHost(module.plugin, services=fake_services, plugin_id="movie-desk") as host:
        status = host.call_tool("movie_status", {})
        assert status["plugin"] == "movie-desk"
        assert status["tmdb_configured"] is True and status["omdb_configured"] is True
        assert status["timeout_seconds"] == 9
        assert SECRET not in json.dumps(status) and OMDB_SECRET not in json.dumps(status)

        search = host.call_tool(
            "movie_search",
            {"query": "Inception", "year": 2010, "media": "movie", "limit": 2},
        )
        assert search["count"] == 2
        assert search["results"][0]["tmdb_id"] == 27205
        assert search["results"][1]["tmdb_id"] == 550

        detail = host.call_tool("movie_detail", {"tmdb_id": 27205})
        assert detail["result"]["title"] == "Inception"
        assert detail["result"]["runtime"] == 148

        tv_detail = host.call_tool(
            "movie_detail", {"tmdb_id": 1396, "media_type": "tv"}
        )
        assert tv_detail["result"]["title"] == "Breaking Bad"
        assert len(tv_detail["result"]["seasons"]) == 2

        resolved = host.call_tool("movie_detail", {"query": "Inception"})
        assert resolved["resolved_from_query"] == "Inception"
        assert resolved["tmdb_id"] == 27205

        trending = host.call_tool(
            "movie_trending", {"media": "all", "window": "day", "limit": 5}
        )
        assert trending["count"] == 2 and trending["skipped"] == 2

        ratings = host.call_tool(
            "movie_ratings", {"title": "Inception", "year": 2010}
        )
        assert ratings["ratings"]["imdb_rating"] == 8.8
        assert ratings["ratings"]["rotten_tomatoes"] == 87

        # ToolParams schema rejections (invalid literal/range/extra key).
        with pytest.raises(ArgumentError):
            host.call_tool("movie_search", {"query": "x", "limit": 21})
        with pytest.raises(ArgumentError):
            host.call_tool("movie_search", {"query": "x", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("movie_search", {"query": "x", "media": "person"})
        with pytest.raises(ArgumentError):
            host.call_tool("movie_search", {"query": "x", "bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("movie_search", {"query": ""})
        with pytest.raises(ArgumentError):
            host.call_tool("movie_detail", {"media_type": "person"})
        with pytest.raises(ArgumentError):
            host.call_tool("movie_trending", {"window": "month"})
        with pytest.raises(ArgumentError):
            host.call_tool("movie_ratings", {"title": 123})

        # Handler-level validation returns ToolError, never raises.
        whitespace = host.call_tool("movie_search", {"query": "   "})
        assert isinstance(whitespace, ToolError)
        assert whitespace.details["reason"] == "invalid_arguments"
        bad_year = host.call_tool("movie_search", {"query": "Inception", "year": 1800})
        assert isinstance(bad_year, ToolError)
        assert bad_year.details["reason"] == "invalid_arguments"
        bad_id = host.call_tool("movie_detail", {"tmdb_id": 0})
        assert isinstance(bad_id, ToolError)
        assert bad_id.details["reason"] == "invalid_arguments"
        bad_imdb = host.call_tool("movie_ratings", {"imdb_id": "1375666"})
        assert isinstance(bad_imdb, ToolError)
        assert bad_imdb.details["reason"] == "invalid_arguments"

        # CLI surfaces.
        root = host.run_command("movie", {})
        assert root.status == 0 and "Usage: eva movie" in root.text

        status_json = host.run_command("movie status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["tmdb_configured"] is True
        status_text = host.run_command("movie status", {})
        assert status_text.status == 0 and "TMDB key configured" in status_text.text

        search_json = host.run_command(
            "movie search",
            {"query": "Inception", "year": 2010, "media": "movie", "limit": 1, "json": True},
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 1 and payload["results"][0]["title"] == "Inception"
        search_text = host.run_command(
            "movie search", {"query": "Breaking Bad", "media": "tv"}
        )
        assert search_text.status == 0
        assert "Breaking Bad" in search_text.text and "#1396" in search_text.text

        detail_json = host.run_command("movie detail", {"tmdb_id": 27205, "json": True})
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["result"]["title"] == "Inception"
        tv_text = host.run_command(
            "movie detail", {"tmdb_id": 1396, "media": "tv"}
        )
        assert tv_text.status == 0
        assert "Breaking Bad" in tv_text.text and "seasons: 2" in tv_text.text
        detail_text = host.run_command("movie detail", {"query": "Inception"})
        assert detail_text.status == 0
        assert "Inception" in detail_text.text and "resolved from query" in detail_text.text

        trending_json = host.run_command(
            "movie trending", {"media": "all", "window": "day", "json": True}
        )
        assert trending_json.status == 0
        trending_payload = json.loads(trending_json.text)
        assert trending_payload["count"] == 2 and trending_payload["skipped"] == 2
        trending_text = host.run_command("movie trending", {"media": "all"})
        assert trending_text.status == 0
        assert "skipped 2" in trending_text.text

        ratings_json = host.run_command(
            "movie ratings", {"title": "Inception", "year": 2010, "json": True}
        )
        assert ratings_json.status == 0
        assert json.loads(ratings_json.text)["ratings"]["metacritic"] == 74
        ratings_text = host.run_command("movie ratings", {"imdb_id": "tt1375666"})
        assert ratings_text.status == 0
        assert "IMDb: 8.8" in ratings_text.text and "Rotten Tomatoes: 87%" in ratings_text.text

        # CLI errors exit 1 with a leading ✗.
        no_id = host.run_command("movie detail", {})
        assert no_id.status == 1 and no_id.text.startswith("✗")
        no_rating = host.run_command("movie ratings", {})
        assert no_rating.status == 1 and no_rating.text.startswith("✗")
        bad_limit = host.run_command("movie search", {"query": "Inception", "limit": 99})
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        assert "limit" in bad_limit.text
        bad_media = host.run_command("movie trending", {"media": "person"})
        assert bad_media.status == 1 and bad_media.text.startswith("✗")
