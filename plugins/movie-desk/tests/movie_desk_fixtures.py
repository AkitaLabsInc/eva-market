"""Shared offline fixtures and helpers for the movie-desk tests."""
from __future__ import annotations

import copy
import json

import pytest
from hermes_sdk.testing import FakeServices

NOW = 1_800_000_000
SECRET = "tmdb-secret-key-value"
ENV_SECRET = "tmdb-env-secret-value"
OMDB_SECRET = "omdb-secret-key-value"
OMDB_ENV_SECRET = "omdb-env-secret-value"


@pytest.fixture(autouse=True)
def _clean_keys(monkeypatch):
    """Keep tests deterministic regardless of the host environment."""
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    monkeypatch.delenv("OMDB_API_KEY", raising=False)


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    """Build an injected fetcher from ``[(url_fragment, payload_or_callable), ...]``."""
    calls = []

    def fetch(url, headers):
        calls.append({"url": url, "headers": headers})
        for fragment, payload in routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    return payload(url)
                return copy.deepcopy(payload)
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


MOVIE_SEARCH_PAYLOAD = {
    "page": 1,
    "results": [
        {
            "id": 27205,
            "title": "Inception",
            "original_title": "Inception",
            "release_date": "2010-07-16",
            "overview": (
                "A thief who steals corporate secrets through the use of dream-sharing "
                "technology is given the inverse task of planting an idea."
            ),
            "poster_path": "/oYuLEt3zVCKq57qu2F8dT7NIa6f.jpg",
            "vote_average": 8.4,
            "popularity": 120.5,
            "adult": False,
        },
        {
            "id": 550,
            "title": "Fight Club",
            "original_title": "Fight Club",
            "release_date": "1999-10-15",
            "overview": "An insomniac office worker forms an underground fight club.",
            "poster_path": "/pB8BM7pdSp6B6Ih7QZ4DrQ3PmJK.jpg",
            "vote_average": 8.4,
            "popularity": 95.25,
        },
        {
            "id": 603,
            "title": "",
            "overview": "Missing title should be skipped.",
        },
        "junk",
    ],
    "total_results": 3,
    "total_pages": 1,
}

TV_SEARCH_PAYLOAD = {
    "page": 1,
    "results": [
        {
            "id": 1396,
            "name": "Breaking Bad",
            "original_name": "Breaking Bad",
            "first_air_date": "2008-01-20",
            "overview": "A chemistry teacher turns to manufacturing methamphetamine.",
            "poster_path": "/ggFHVNu6YYI5L9pCfOacjizRGt.jpg",
            "vote_average": 8.9,
            "popularity": 250.75,
            "media_type": "tv",
        },
        {
            "id": 60059,
            "name": "Better Call Saul",
            "first_air_date": "2015-02-08",
            "overview": "The trials of a small-time lawyer.",
            "poster_path": "/fC9E1xZ3p8vQ8x1Y5yT7mG9aU4zW.jpg",
            "vote_average": 8.7,
            "popularity": 110.0,
        },
        {"id": 0, "name": "Invalid id"},
    ],
    "total_results": 2,
    "total_pages": 1,
}

MOVIE_DETAIL_PAYLOAD = {
    "id": 27205,
    "title": "Inception",
    "original_title": "Inception",
    "tagline": "Your mind is the scene of the crime.",
    "overview": (
        "A thief who steals corporate secrets through the use of dream-sharing "
        "technology is given the inverse task of planting an idea."
    ),
    "genres": [
        {"id": 28, "name": "Action"},
        {"id": 878, "name": "Science Fiction"},
        {"id": 53, "name": "Thriller"},
    ],
    "runtime": 148,
    "release_date": "2010-07-16",
    "status": "Released",
    "vote_average": 8.4,
    "vote_count": 35000,
    "poster_path": "/oYuLEt3zVCKq57qu2F8dT7NIa6f.jpg",
    "backdrop_path": "/8ZTVqvKDQ8emSGUEMjsS4yHAwrp.jpg",
    "homepage": "https://www.inceptionmovie.com/",
    "imdb_id": "tt1375666",
    "external_ids": {"imdb_id": "tt1375666"},
    "credits": {
        "cast": [
            {"name": "Leonardo DiCaprio", "character": "Dom Cobb"},
            {"name": "Joseph Gordon-Levitt", "character": "Arthur"},
            {"name": "Elliot Page", "character": "Ariadne"},
            {"name": "Tom Hardy", "character": "Eames"},
            {"name": "Ken Watanabe", "character": "Saito"},
            {"name": "Cillian Murphy", "character": "Robert Fischer"},
        ],
        "crew": [
            {"name": "Christopher Nolan", "job": "Director"},
            {"name": "Emma Thomas", "job": "Producer"},
            {"name": "Christopher Nolan", "job": "Writer"},
        ],
    },
    "recommendations": {"page": 1, "results": [], "total_pages": 1, "total_results": 0},
}

MOVIE_DETAIL_NO_IMDB_PAYLOAD = copy.deepcopy(MOVIE_DETAIL_PAYLOAD)
MOVIE_DETAIL_NO_IMDB_PAYLOAD["imdb_id"] = ""
MOVIE_DETAIL_NO_IMDB_PAYLOAD["credits"]["crew"] = []

MOVIE_DETAIL_NO_IMDB_PAYLOAD["external_ids"] = {"imdb_id": "tt1375666"}

TV_DETAIL_PAYLOAD = {
    "id": 1396,
    "name": "Breaking Bad",
    "original_name": "Breaking Bad",
    "tagline": "Remember my name.",
    "overview": "A high school chemistry teacher turns to manufacturing methamphetamine.",
    "genres": [{"id": 18, "name": "Drama"}, {"id": 80, "name": "Crime"}],
    "episode_run_time": [47],
    "first_air_date": "2008-01-20",
    "status": "Ended",
    "vote_average": 8.9,
    "vote_count": 12000,
    "poster_path": "/ggFHVNu6YYI5L9pCfOacjizRGt.jpg",
    "backdrop_path": "/tsRy63Mu5cu8etL1X7ZLyf7UP1M.jpg",
    "homepage": "https://www.amc.com/shows/breaking-bad",
    "external_ids": {"imdb_id": "tt0903747"},
    "created_by": [{"id": 66633, "name": "Vince Gilligan"}],
    "seasons": [
        {
            "season_number": 1,
            "name": "Season 1",
            "episode_count": 7,
            "air_date": "2008-01-20",
            "poster_path": "/1BP4xYv9ZG4ZVHkL7ocOziBbSYH.jpg",
        },
        {
            "season_number": 2,
            "name": "Season 2",
            "episode_count": 13,
            "air_date": "2009-03-08",
            "poster_path": None,
        },
        "junk-season",
    ],
    "credits": {
        "cast": [
            {"name": "Bryan Cranston", "character": "Walter White"},
            {"name": "Aaron Paul", "character": "Jesse Pinkman"},
        ],
        "crew": [],
    },
}

TRENDING_ALL_PAYLOAD = {
    "page": 1,
    "results": [
        {
            "id": 550,
            "media_type": "movie",
            "title": "Fight Club",
            "original_title": "Fight Club",
            "release_date": "1999-10-15",
            "overview": "An insomniac office worker forms an underground fight club.",
            "poster_path": "/pB8BM7pdSp6B6Ih7QZ4DrQ3PmJK.jpg",
            "vote_average": 8.4,
            "popularity": 99.1,
        },
        {
            "id": 1396,
            "media_type": "tv",
            "name": "Breaking Bad",
            "original_name": "Breaking Bad",
            "first_air_date": "2008-01-20",
            "overview": "A chemistry teacher turns to manufacturing methamphetamine.",
            "poster_path": "/ggFHVNu6YYI5L9pCfOacjizRGt.jpg",
            "vote_average": 8.9,
            "popularity": 205.0,
        },
        {"id": 287, "media_type": "person", "name": "Brad Pitt", "popularity": 12.3},
        {"id": 999, "media_type": "movie", "title": ""},
    ],
    "total_results": 3,
    "total_pages": 1,
}

OMDB_PAYLOAD = {
    "Title": "Inception",
    "Year": "2010",
    "Rated": "PG-13",
    "Released": "16 Jul 2010",
    "Runtime": "148 min",
    "Genre": "Action, Adventure, Sci-Fi",
    "Director": "Christopher Nolan",
    "Writer": "Christopher Nolan",
    "Actors": "Leonardo DiCaprio, Joseph Gordon-Levitt, Elliot Page, Tom Hardy",
    "Plot": (
        "A thief who steals corporate secrets through the use of dream-sharing "
        "technology is given the inverse task of planting an idea."
    ),
    "Language": "English, Japanese, French",
    "Country": "United States, United Kingdom",
    "Awards": "Won 4 Oscars. 159 wins & 220 nominations total",
    "Poster": "https://example.invalid/poster.jpg",
    "Ratings": [
        {"Source": "Internet Movie Database", "Value": "8.8/10"},
        {"Source": "Rotten Tomatoes", "Value": "87%"},
        {"Source": "Metacritic", "Value": "74/100"},
    ],
    "Metascore": "74",
    "imdbRating": "8.8",
    "imdbVotes": "2,456,789",
    "imdbID": "tt1375666",
    "Type": "movie",
    "DVD": "07 Dec 2010",
    "BoxOffice": "$292,587,330",
    "Production": "N/A",
    "Website": "N/A",
    "Response": "True",
}

OMDB_MINIMAL_PAYLOAD = {
    "Title": "Some Series",
    "Year": "2010–2015",
    "Rated": "N/A",
    "Runtime": "N/A",
    "Genre": "N/A",
    "Director": "N/A",
    "Actors": "N/A",
    "Plot": "N/A",
    "Ratings": [{"Source": "Internet Movie Database", "Value": "7.5/10"}],
    "Metascore": "N/A",
    "imdbRating": "7.5",
    "imdbVotes": "N/A",
    "imdbID": "tt1234567",
    "Response": "True",
}
