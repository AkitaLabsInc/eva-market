"""Event Scout: Ticketmaster auth, normalization, errors, CLI (offline)."""
from __future__ import annotations

import copy
import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from event_scout_test_support import ROOT, load_package, submodule

NOW = 1_800_000_000
SECRET = "tm-secret-key-value"
ENV_SECRET = "tm-env-secret-value"

SEARCH_PAYLOAD = {
    "_embedded": {
        "events": [
            {
                "id": "G5diZfkn0B-bh",
                "name": "Radiohead: Live in Toronto",
                "type": "event",
                "url": "https://www.ticketmaster.com/event/G5diZfkn0B-bh",
                "images": [
                    {
                        "ratio": "16_9",
                        "url": "https://img.example/small.jpg",
                        "width": 205,
                        "height": 115,
                        "fallback": False,
                    },
                    {
                        "ratio": "3_2",
                        "url": "https://img.example/fallback-big.jpg",
                        "width": 2048,
                        "height": 1365,
                        "fallback": True,
                    },
                    {
                        "ratio": "16_9",
                        "url": "https://img.example/big.jpg",
                        "width": 1136,
                        "height": 639,
                        "fallback": False,
                    },
                    {
                        "ratio": "4_3",
                        "url": "https://img.example/no-ratio.jpg",
                        "width": 9999,
                        "height": 9999,
                    },
                    {
                        "ratio": "16_9",
                        "url": "javascript:alert(1)",
                        "width": 9999,
                        "height": 9999,
                    },
                    {"ratio": "16_9", "width": 10, "height": 10},
                    "junk",
                ],
                "dates": {
                    "start": {
                        "localDate": "2027-07-27",
                        "localTime": "19:30:00",
                        "dateTime": "2027-07-27T23:30:00Z",
                        "dateTBD": False,
                        "dateTBA": False,
                        "timeTBA": False,
                        "noSpecificTime": False,
                    },
                    "timezone": "America/Toronto",
                    "status": {"code": "onsale"},
                },
                "classifications": [
                    {
                        "primary": True,
                        "segment": {"id": "seg-music", "name": "Music"},
                        "genre": {"id": "gen-rock", "name": "Rock"},
                        "subGenre": {"id": "sub-alt", "name": "Alternative Rock"},
                    }
                ],
                "priceRanges": [
                    {
                        "type": "standard",
                        "currency": "CAD",
                        "min": 80.5,
                        "max": 250,
                    },
                    {
                        "type": "resale",
                        "currency": "CAD",
                        "min": 120,
                        "max": 300,
                    },
                ],
                "_embedded": {
                    "venues": [
                        {
                            "id": "KovZpZA7AAEA",
                            "name": "Rogers Centre",
                            "type": "venue",
                            "url": "https://www.ticketmaster.ca/venue/123",
                            "city": {"name": "Toronto"},
                            "state": {"name": "Ontario", "stateCode": "ON"},
                            "country": {"name": "Canada", "countryCode": "CA"},
                            "address": {"line1": "1 Blue Jays Way"},
                            "location": {
                                "latitude": "43.6414",
                                "longitude": "-79.3894",
                            },
                            "postalCode": "M5V 1J3",
                            "timezone": "America/Toronto",
                            "upcomingEvents": {"ticketmaster": 45, "universe": 5},
                        }
                    ],
                    "attractions": [
                        {
                            "id": "K8vZ91713wV",
                            "name": "Radiohead",
                            "url": "https://www.ticketmaster.com/artist/123",
                        },
                        {"id": "K8vZ91713wW", "name": "Guest Artist"},
                    ],
                },
            },
            {
                "id": "MINIMAL-1",
                "name": "Minimal Event",
            },
        ]
    },
    "page": {"size": 20, "totalElements": 2, "totalPages": 1, "number": 0},
}

DETAIL_PAYLOAD = {
    "id": "G5diZfkn0B-bh",
    "name": "Radiohead: Live in Toronto",
    "type": "event",
    "url": "https://www.ticketmaster.com/event/G5diZfkn0B-bh",
    "description": "A live show in Toronto.",
    "info": "Doors open at 18:30.",
    "pleaseNote": "No large bags.",
    "images": [
        {
            "ratio": "16_9",
            "url": "https://img.example/detail-small.jpg",
            "width": 640,
            "height": 360,
            "fallback": False,
            "attribution": "Photo credit",
        },
        {
            "ratio": "16_9",
            "url": "https://img.example/detail-big.jpg",
            "width": 2048,
            "height": 1152,
            "fallback": False,
        },
    ],
    "dates": {
        "start": {
            "localDate": "2027-07-27",
            "localTime": "19:30:00",
            "dateTime": "2027-07-27T23:30:00Z",
            "dateTBD": False,
            "dateTBA": False,
            "timeTBA": False,
            "noSpecificTime": False,
        },
        "end": {
            "localDate": "2027-07-28",
            "localTime": "00:30:00",
            "dateTime": "2027-07-28T04:30:00Z",
        },
        "timezone": "America/Toronto",
        "status": {"code": "rescheduled"},
        "spanMultipleDays": False,
    },
    "classifications": [
        {
            "primary": True,
            "segment": {"id": "seg-music", "name": "Music"},
            "genre": {"id": "gen-rock", "name": "Rock"},
            "subGenre": {"id": "sub-alt", "name": "Alternative Rock"},
        },
        {
            "primary": False,
            "segment": {"id": "seg-arts", "name": "Arts & Theatre"},
        },
    ],
    "priceRanges": [
        {"type": "standard", "currency": "CAD", "min": 80.5, "max": 250},
        {"type": "resale", "currency": "CAD", "min": 120, "max": 300},
    ],
    "_embedded": {
        "venues": [
            {
                "id": "KovZpZA7AAEA",
                "name": "Rogers Centre",
                "type": "venue",
                "url": "https://www.ticketmaster.ca/venue/123",
                "city": {"name": "Toronto"},
                "state": {"name": "Ontario", "stateCode": "ON"},
                "country": {"name": "Canada", "countryCode": "CA"},
                "address": {"line1": "1 Blue Jays Way", "line2": "Gate 5"},
                "location": {"latitude": "43.6414", "longitude": "-79.3894"},
                "postalCode": "M5V 1J3",
                "timezone": "America/Toronto",
                "upcomingEvents": {"ticketmaster": 45, "universe": 5},
            }
        ],
        "attractions": [
            {
                "id": "K8vZ91713wV",
                "name": "Radiohead",
                "url": "https://www.ticketmaster.com/artist/123",
                "classifications": [
                    {"segment": {"name": "Music"}, "primary": True}
                ],
            },
            {"id": "K8vZ91713wW", "name": "Guest Artist"},
            {"id": "no-name"},
        ],
    },
}

VENUES_PAYLOAD = {
    "_embedded": {
        "venues": [
            {
                "id": "KovZpZA7AAEA",
                "name": "Rogers Centre",
                "type": "venue",
                "url": "https://www.ticketmaster.ca/venue/123",
                "address": {"line1": "1 Blue Jays Way", "line2": "Gate 5"},
                "city": {"name": "Toronto"},
                "state": {"name": "Ontario", "stateCode": "ON"},
                "country": {"name": "Canada", "countryCode": "CA"},
                "postalCode": "M5V 1J3",
                "location": {"latitude": "43.6414", "longitude": "-79.3894"},
                "timezone": "America/Toronto",
                "upcomingEvents": {"ticketmaster": 45, "universe": 5},
            },
            {
                "id": "KovZpZAFnIJA",
                "name": "Ottawa Hall",
                "type": "venue",
                "city": {"name": "Ottawa"},
                "state": {"stateCode": "ON"},
                "country": {"countryCode": "CA"},
            },
            {"name": "No id venue"},
            {"id": "no-name"},
            "junk",
        ]
    },
    "page": {"size": 20, "totalElements": 5, "totalPages": 1, "number": 0},
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return copy.deepcopy(value)
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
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


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "event_detail",
        "event_search",
        "event_status",
        "event_venues",
    ]
    assert module.TOOLSET == "event-scout"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: event-scout" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in ("ticketmaster_api_key", "request_timeout_seconds"):
        assert f"  {key}:" in text
    assert "env: TICKETMASTER_API_KEY" in text
    assert "type: secret" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "event",
        "event detail",
        "event search",
        "event status",
        "event venues",
    ]
    for filename in ("README.md", "LICENSE", "store.py", "tools.py", "cli.py"):
        assert (ROOT / filename).is_file()
    assert (ROOT / "assets" / "banner.png").is_file()


def test_status_key_sources_and_no_secret_leak(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.delenv("TICKETMASTER_API_KEY", raising=False)

    plain = store_mod.EventStore(_services(tmp_path)).status()
    assert plain["ok"] is True
    assert plain["base_url"] == "https://app.ticketmaster.com/discovery/v2/"
    assert plain["endpoints"]["event_search"] == (
        "https://app.ticketmaster.com/discovery/v2/events.json"
    )
    assert plain["endpoints"]["event_venues"] == (
        "https://app.ticketmaster.com/discovery/v2/venues.json"
    )
    assert plain["endpoints"]["event_detail"] == (
        "https://app.ticketmaster.com/discovery/v2/events/{id}.json"
    )
    assert plain["key_configured"] is False
    assert plain["key_source"] == "none"
    assert plain["requires_key"] is True
    assert plain["key_setting"] == "ticketmaster_api_key"
    assert plain["key_env_var"] == "TICKETMASTER_API_KEY"
    assert plain["settings"] == {"request_timeout_seconds": 15}
    assert plain["limits"]["search_limit_max"] == 50
    assert plain["limits"]["search_limit_default"] == 20
    assert plain["limits"]["deep_paging_max_items"] == 1000
    assert "terms" in plain["terms_url"]
    assert "Ticketmaster" in plain["attribution"]
    notes = " ".join(plain["notes"])
    assert "HTTP 401" in notes and "size * page < 1000" in notes
    assert "2027-01-02" in notes and "city" in notes
    assert "5000" in notes

    from_settings = store_mod.EventStore(
        _services(tmp_path, ticketmaster_api_key=SECRET)
    ).status()
    assert from_settings["key_configured"] is True
    assert from_settings["key_source"] == "settings"
    assert SECRET not in json.dumps(from_settings)

    monkeypatch.setenv("TICKETMASTER_API_KEY", ENV_SECRET)
    from_env = store_mod.EventStore(_services(tmp_path)).status()
    assert from_env["key_configured"] is True
    assert from_env["key_source"] == "env"
    assert ENV_SECRET not in json.dumps(from_env)

    both = store_mod.EventStore(
        _services(tmp_path, ticketmaster_api_key=SECRET)
    ).status()
    assert both["key_source"] == "settings"
    assert SECRET not in json.dumps(both) and ENV_SECRET not in json.dumps(both)


def test_missing_key_and_validation_toolerror(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    monkeypatch.delenv("TICKETMASTER_API_KEY", raising=False)
    services = _services(tmp_path)

    searched = tools_mod.search(services, tools_mod.SearchParams(city="Toronto"))
    assert isinstance(searched, ToolError)
    assert searched.details["reason"] == "missing_key"
    assert "ticketmaster_api_key" in searched.message
    assert "TICKETMASTER_API_KEY" in searched.message

    detail = tools_mod.detail(services, tools_mod.DetailParams(id="G5diZfkn0B-bh"))
    assert isinstance(detail, ToolError)
    assert detail.details["reason"] == "missing_key"

    venues = tools_mod.venues(services, tools_mod.VenuesParams(city="Toronto"))
    assert isinstance(venues, ToolError)
    assert venues.details["reason"] == "missing_key"

    invalid = tools_mod.search(
        services, tools_mod.SearchParams(start_date="2027/01/01")
    )
    assert isinstance(invalid, ToolError)
    assert invalid.details["reason"] == "invalid_arguments"
    assert "start_date" in invalid.message

    status = tools_mod.status(services)
    assert isinstance(status, dict) and status["ok"] is True


def test_search_params_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "/discovery/v2/events.json": SEARCH_PAYLOAD,
        }
    )
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    store = store_mod.EventStore(services, fetcher=fetch, clock=lambda: NOW)
    result = store.search(
        keyword="Radiohead",
        city="Toronto",
        state="ON",
        country="CA",
        classification="music",
        start_date="2027-07-01",
        end_date="2027-07-31",
        limit=10,
        page=2,
    )

    assert result["ok"] is True
    assert result["source"] == "ticketmaster" and result["api_version"] == "v2"
    assert result["count"] == 2 and result["returned_by_api"] == 2
    assert result["skipped"] == 0
    assert result["query"] == {
        "keyword": "Radiohead",
        "city": "Toronto",
        "state": "ON",
        "country": "CA",
        "classification": "Music",
        "start_date": "2027-07-01",
        "end_date": "2027-07-31",
        "start_date_time": "2027-07-01T00:00:00Z",
        "end_date_time": "2027-07-31T23:59:59Z",
        "limit": 10,
        "page": 2,
        "sort": "date,asc",
    }
    assert result["page"] == {
        "size": 20,
        "total_elements": 2,
        "total_pages": 1,
        "number": 0,
    }
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "Ticketmaster" in result["attribution"]
    assert "official" in result["note"]

    first = result["events"][0]
    assert first["id"] == "G5diZfkn0B-bh"
    assert first["name"] == "Radiohead: Live in Toronto"
    assert first["type"] == "event"
    assert first["classification"] == "Music"
    assert first["date_local"] == "2027-07-27"
    assert first["time_local"] == "19:30:00"
    assert first["date_utc"] == "2027-07-27T23:30:00Z"
    assert first["timezone"] == "America/Toronto"
    assert first["status"] == "onsale"
    assert first["venue"] == {
        "name": "Rogers Centre",
        "city": "Toronto",
        "state": "ON",
        "country": "CA",
        "lat": 43.6414,
        "lon": -79.3894,
    }
    assert first["attractions"] == ["Radiohead", "Guest Artist"]
    assert first["price_range"] == {
        "min": 80.5,
        "max": 250,
        "currency": "CAD",
        "type": "standard",
    }
    assert first["url"] == "https://www.ticketmaster.com/event/G5diZfkn0B-bh"
    assert first["image"] == "https://img.example/big.jpg"

    second = result["events"][1]
    assert second["id"] == "MINIMAL-1"
    assert second["name"] == "Minimal Event"
    assert second["type"] == "event"
    assert second["classification"] is None
    assert second["date_local"] is None and second["date_utc"] is None
    assert second["status"] is None
    assert second["venue"] is None
    assert second["attractions"] == []
    assert second["price_range"] is None
    assert second["url"] is None and second["image"] is None

    serialized = json.dumps(result)
    assert SECRET not in serialized
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "app.ticketmaster.com"
    assert parsed.path == "/discovery/v2/events.json"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["apikey"] == [SECRET]
    assert query["keyword"] == ["Radiohead"]
    assert query["city"] == ["Toronto"]
    assert query["stateCode"] == ["ON"]
    assert query["countryCode"] == ["CA"]
    assert query["classificationName"] == ["Music"]
    assert query["startDateTime"] == ["2027-07-01T00:00:00Z"]
    assert query["endDateTime"] == ["2027-07-31T23:59:59Z"]
    assert query["size"] == ["10"] and query["page"] == ["2"]
    assert query["sort"] == ["date,asc"]
    assert headers["User-Agent"].startswith("EvaEventScout/0.1")
    assert headers["Accept"] == "application/json"


def test_search_classification_aliases_and_defaults(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/discovery/v2/events.json": {"page": {}}})
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    store = store_mod.EventStore(services, fetcher=fetch)

    for raw, expected in (
        ("music", "Music"),
        ("sports", "Sports"),
        ("arts&theatre", "Arts & Theatre"),
        ("Arts & Theatre", "Arts & Theatre"),
        ("arts_theatre", "Arts & Theatre"),
        ("family", "Family"),
        ("film", "Film"),
        ("miscellaneous", "Miscellaneous"),
        ("Comedy", "Comedy"),
        ("  Stand   Up  ", "Stand Up"),
    ):
        result = store.search(classification=raw)
        assert result["query"]["classification"] == expected
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
        assert query["classificationName"] == [expected]

    result = store.search()
    assert result["query"]["limit"] == 20
    assert result["query"]["page"] == 0
    assert result["query"]["keyword"] is None
    assert result["query"]["country"] is None
    assert result["query"]["classification"] is None
    assert result["query"]["start_date"] is None
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["size"] == ["20"] and query["page"] == ["0"]
    assert query["sort"] == ["date,asc"]
    for omitted in (
        "keyword",
        "city",
        "stateCode",
        "countryCode",
        "classificationName",
        "startDateTime",
        "endDateTime",
    ):
        assert omitted not in query

    store.search(state="on", country="ca")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-1][0]).query)
    assert query["stateCode"] == ["ON"] and query["countryCode"] == ["CA"]


def test_search_validation_and_deep_paging(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/discovery/v2/events.json": {"page": {}}})
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    store = store_mod.EventStore(services, fetcher=fetch)

    for kwargs in (
        {"keyword": "x" * 121},
        {"keyword": "bad\x00keyword"},
        {"city": "x" * 101},
        {"state": "Ontario"},
        {"state": "O"},
        {"country": "USA"},
        {"country": "C1"},
        {"classification": "x" * 81},
        {"start_date": "2027/01/01"},
        {"start_date": "2027-02-30"},
        {"end_date": "2027-7-1"},
        {"start_date": 20270101},
        {"start_date": "2027-02-02", "end_date": "2027-02-01"},
        {"limit": 0},
        {"limit": 51},
        {"limit": 1.5},
        {"limit": True},
        {"page": -1},
        {"page": 1000},
        {"page": 1.5},
        {"page": False},
        {"limit": 20, "page": 50},
        {"limit": 50, "page": 20},
        {"limit": 1, "page": 1000},
    ):
        with pytest.raises(store_mod.EventError) as info:
            store.search(**kwargs)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    # Edge of the deep-paging rule: limit * page < 1000.
    assert store.search(limit=10, page=99)["query"]["page"] == 99
    assert store.search(limit=1, page=999)["query"]["page"] == 999
    assert store.search(limit=50, page=19)["query"]["page"] == 19

    clamped = store_mod.EventStore(
        _services(
            tmp_path,
            ticketmaster_api_key=SECRET,
            request_timeout_seconds=0,
        ),
        fetcher=fetch,
    )
    assert clamped.status()["settings"] == {"request_timeout_seconds": 1}
    clamped_high = store_mod.EventStore(
        _services(
            tmp_path,
            ticketmaster_api_key=SECRET,
            request_timeout_seconds=999,
        ),
        fetcher=fetch,
    )
    assert clamped_high.status()["settings"] == {"request_timeout_seconds": 120}


def test_search_empty_bad_and_skipped_payloads(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, ticketmaster_api_key=SECRET)

    empty_store = store_mod.EventStore(
        services, fetcher=lambda url, headers: {"page": {"size": 20}}, clock=lambda: NOW
    )
    empty = empty_store.search(city="Nowhere")
    assert empty["ok"] is True
    assert empty["count"] == 0 and empty["events"] == []
    assert "No events matched" in empty["note"]
    assert empty["page"]["number"] is None

    bare_store = store_mod.EventStore(
        services, fetcher=lambda url, headers: {}
    )
    bare = bare_store.search()
    assert bare["ok"] is True and bare["events"] == []

    for bad in (
        [],
        "nope",
        None,
        3,
        {"_embedded": "nope"},
        {"_embedded": {"events": "nope"}},
        {"_embedded": {"events": {}}},
    ):
        bad_store = store_mod.EventStore(
            services, fetcher=lambda url, headers, b=bad: b
        )
        with pytest.raises(store_mod.EventError) as info:
            bad_store.search()
        assert info.value.reason == "bad_upstream_response"

    mixed = {
        "_embedded": {
            "events": [
                None,
                "junk",
                {"id": "no-name"},
                {"name": "No id"},
                {"id": "ok-1", "name": "Good Event"},
                {"id": "ok-2", "name": "Second Event"},
            ]
        }
    }
    mixed_store = store_mod.EventStore(
        services, fetcher=lambda url, headers: copy.deepcopy(mixed)
    )
    result = mixed_store.search()
    assert result["count"] == 2 and result["returned_by_api"] == 6
    assert result["skipped"] == 4
    assert [event["id"] for event in result["events"]] == ["ok-1", "ok-2"]

    all_bad = store_mod.EventStore(
        services, fetcher=lambda url, headers: {"_embedded": {"events": [None, {"id": "x"}]}}
    )
    bad_result = all_bad.search()
    assert bad_result["events"] == [] and bad_result["skipped"] == 2
    assert "No usable events" in bad_result["note"]


def test_detail_endpoint_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/discovery/v2/events/": DETAIL_PAYLOAD})
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    store = store_mod.EventStore(services, fetcher=fetch, clock=lambda: NOW)

    result = store.detail("G5diZfkn0B-bh")
    assert result["ok"] is True
    assert result["source"] == "ticketmaster" and result["api_version"] == "v2"
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "Ticketmaster" in result["attribution"]
    assert "official" in result["note"]

    event = result["event"]
    assert event["id"] == "G5diZfkn0B-bh"
    assert event["name"] == "Radiohead: Live in Toronto"
    assert event["classification"] == "Music"
    assert event["date_local"] == "2027-07-27"
    assert event["date_utc"] == "2027-07-27T23:30:00Z"
    assert event["status"] == "rescheduled"
    assert event["description"] == "A live show in Toronto."
    assert event["info"] == "Doors open at 18:30."
    assert event["please_note"] == "No large bags."
    assert event["dates"]["start"] == {
        "local_date": "2027-07-27",
        "local_time": "19:30:00",
        "date_time": "2027-07-27T23:30:00Z",
        "date_tbd": False,
        "date_tba": False,
        "time_tba": False,
        "no_specific_time": False,
    }
    assert event["dates"]["end"]["local_date"] == "2027-07-28"
    assert event["dates"]["status"] == "rescheduled"
    assert event["dates"]["timezone"] == "America/Toronto"
    assert event["dates"]["span_multiple_days"] is False
    assert event["venue"] == {
        "id": "KovZpZA7AAEA",
        "name": "Rogers Centre",
        "type": "venue",
        "url": "https://www.ticketmaster.ca/venue/123",
        "address": "1 Blue Jays Way, Gate 5",
        "city": "Toronto",
        "state": "ON",
        "state_name": "Ontario",
        "country": "CA",
        "country_name": "Canada",
        "postal_code": "M5V 1J3",
        "lat": 43.6414,
        "lon": -79.3894,
        "timezone": "America/Toronto",
        "upcoming_events": 50,
    }
    assert event["attractions"] == [
        {
            "id": "K8vZ91713wV",
            "name": "Radiohead",
            "url": "https://www.ticketmaster.com/artist/123",
            "classification": "Music",
        },
        {
            "id": "K8vZ91713wW",
            "name": "Guest Artist",
            "url": None,
            "classification": None,
        },
    ]
    assert len(event["price_ranges"]) == 2
    assert event["price_range"] == event["price_ranges"][0]
    assert event["price_ranges"][1] == {
        "min": 120,
        "max": 300,
        "currency": "CAD",
        "type": "resale",
    }
    assert len(event["images"]) == 2
    assert event["images"][0]["attribution"] == "Photo credit"
    assert event["image"] == "https://img.example/detail-big.jpg"
    assert len(event["classifications"]) == 2
    assert event["classifications"][0]["segment"] == {
        "id": "seg-music",
        "name": "Music",
    }
    assert event["classifications"][0]["sub_genre"] == {
        "id": "sub-alt",
        "name": "Alternative Rock",
    }
    assert event["url"] == "https://www.ticketmaster.com/event/G5diZfkn0B-bh"

    serialized = json.dumps(result)
    assert SECRET not in serialized
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "app.ticketmaster.com"
    assert parsed.path == "/discovery/v2/events/G5diZfkn0B-bh.json"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {"apikey": [SECRET]}
    assert headers["User-Agent"].startswith("EvaEventScout/0.1")


def test_detail_ids_errors_and_not_found(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    calls = []

    def fetch(url, headers):
        calls.append(url)
        return copy.deepcopy(DETAIL_PAYLOAD)

    store = store_mod.EventStore(services, fetcher=fetch)
    for bad in (
        "",
        "   ",
        "has space",
        "../etc/passwd",
        "id/with/slash",
        "id?x=1",
        "a" * 65,
        None,
        True,
        123,
    ):
        with pytest.raises(store_mod.EventError) as info:
            store.detail(bad)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    for bad in (
        [],
        "nope",
        None,
        {},
        {"id": "only-id"},
        {"name": "only-name"},
        {"fault": {"faultstring": "Invalid ApiKey"}},
    ):
        bad_store = store_mod.EventStore(
            services, fetcher=lambda url, headers, b=bad: copy.deepcopy(b)
        )
        with pytest.raises(store_mod.EventError) as info:
            bad_store.detail("G5diZfkn0B-bh")
        expected = "http" if isinstance(bad, dict) and "fault" in bad else "bad_upstream_response"
        assert info.value.reason == expected

    # HTTP 404 from urlopen becomes not_found; other HTTP errors stay http.
    def raise_404(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"fault":{"faultstring":"not found"}}'),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", raise_404)
    no_fetch = store_mod.EventStore(services)
    with pytest.raises(store_mod.EventError) as info:
        no_fetch.detail("MISSING-EVENT")
    assert info.value.reason == "not_found"
    assert "MISSING-EVENT" in str(info.value)
    assert SECRET not in str(info.value)


def test_venues_search_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/discovery/v2/venues.json": VENUES_PAYLOAD})
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    store = store_mod.EventStore(services, fetcher=fetch, clock=lambda: NOW)

    result = store.venues(keyword="Rogers", city="Toronto", limit=5, page=1)
    assert result["ok"] is True
    assert result["source"] == "ticketmaster" and result["api_version"] == "v2"
    assert result["query"] == {
        "keyword": "Rogers",
        "city": "Toronto",
        "limit": 5,
        "page": 1,
    }
    assert result["returned_by_api"] == 5
    assert result["skipped"] == 3
    assert result["filtered_out"] == 1
    assert result["count"] == 1
    assert result["fetched_at"] == store_mod.iso_utc(NOW)
    assert "Ticketmaster" in result["attribution"]
    assert "official" in result["note"]
    venue = result["venues"][0]
    assert venue == {
        "id": "KovZpZA7AAEA",
        "name": "Rogers Centre",
        "type": "venue",
        "url": "https://www.ticketmaster.ca/venue/123",
        "address": "1 Blue Jays Way, Gate 5",
        "city": "Toronto",
        "state": "ON",
        "state_name": "Ontario",
        "country": "CA",
        "country_name": "Canada",
        "postal_code": "M5V 1J3",
        "lat": 43.6414,
        "lon": -79.3894,
        "timezone": "America/Toronto",
        "upcoming_events": 50,
    }
    serialized = json.dumps(result)
    assert SECRET not in serialized
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "app.ticketmaster.com"
    assert parsed.path == "/discovery/v2/venues.json"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {
        "apikey": [SECRET],
        "keyword": ["Rogers"],
        "city": ["Toronto"],
        "size": ["5"],
        "page": ["1"],
    }
    assert headers["User-Agent"].startswith("EvaEventScout/0.1")

    # City filter is case-insensitive and drops venues whose city is unknown.
    by_city = store.venues(city="toronto")
    assert [v["id"] for v in by_city["venues"]] == ["KovZpZA7AAEA"]
    assert by_city["filtered_out"] == 1

    # Keyword-only keeps both valid venues without city filtering.
    by_keyword = store.venues(keyword="Hall")
    assert [v["id"] for v in by_keyword["venues"]] == [
        "KovZpZA7AAEA",
        "KovZpZAFnIJA",
    ]
    assert by_keyword["filtered_out"] == 0

    # Empty venue results are normal with an honest note.
    empty_store = store_mod.EventStore(
        services, fetcher=lambda url, headers: {"page": {"size": 20}}, clock=lambda: NOW
    )
    empty_city = empty_store.venues(city="Nowhere")
    assert empty_city["venues"] == [] and empty_city["count"] == 0
    assert "No venues matched" in empty_city["note"]
    assert "does not document `city`" in empty_city["note"]

    empty_keyword = empty_store.venues(keyword="NoSuchVenue")
    assert empty_keyword["venues"] == []
    assert "No venues matched" in empty_keyword["note"]
    assert "does not document `city`" not in empty_keyword["note"]


def test_venues_validation_and_bad_payloads(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/discovery/v2/venues.json": VENUES_PAYLOAD})
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    store = store_mod.EventStore(services, fetcher=fetch)

    for kwargs in (
        {},
        {"keyword": "   ", "city": ""},
        {"keyword": "x" * 121},
        {"city": "x" * 101},
        {"keyword": "bad\x00name"},
        {"keyword": "Hall", "limit": 0},
        {"keyword": "Hall", "limit": 51},
        {"keyword": "Hall", "page": -1},
        {"keyword": "Hall", "page": 1000},
        {"keyword": "Hall", "limit": 20, "page": 50},
    ):
        with pytest.raises(store_mod.EventError) as info:
            store.venues(**kwargs)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    for bad in (
        [],
        "nope",
        None,
        {"_embedded": []},
        {"_embedded": {"venues": "nope"}},
    ):
        bad_store = store_mod.EventStore(
            services, fetcher=lambda url, headers, b=bad: b
        )
        with pytest.raises(store_mod.EventError) as info:
            bad_store.venues(city="Toronto")
        assert info.value.reason == "bad_upstream_response"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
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
        if "/discovery/v2/events/G5" in request.full_url:
            return _FakeResponse(DETAIL_PAYLOAD)
        if "/discovery/v2/venues.json" in request.full_url:
            return _FakeResponse(VENUES_PAYLOAD)
        return _FakeResponse(SEARCH_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(
        tmp_path, ticketmaster_api_key=SECRET, request_timeout_seconds=11
    )
    store = store_mod.EventStore(services, clock=lambda: NOW)
    searched = store.search(keyword="Radiohead", limit=2)
    assert searched["count"] == 2
    first = captured[0]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(first["url"]).query)
    assert query["apikey"] == [SECRET]
    assert query["keyword"] == ["Radiohead"] and query["size"] == ["2"]
    assert first["headers"]["user-agent"].startswith("EvaEventScout/0.1")
    assert first["headers"]["accept"] == "application/json"
    assert first["timeout"] == 11.0
    assert first["method"] == "GET"

    detail = store.detail("G5diZfkn0B-bh")
    assert detail["event"]["name"] == "Radiohead: Live in Toronto"
    assert urllib.parse.urlsplit(captured[1]["url"]).path == (
        "/discovery/v2/events/G5diZfkn0B-bh.json"
    )

    venues = store.venues(city="Toronto")
    assert venues["count"] == 1
    assert urllib.parse.urlsplit(captured[2]["url"]).path == (
        "/discovery/v2/venues.json"
    )

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"x" * 500),
    )
    with pytest.raises(store_mod.EventError) as info:
        store.search()
    assert info.value.reason == "too_large"
    assert SECRET not in str(info.value)

    def bad_json(request, timeout=None):
        return _FakeResponse(b"not json")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", bad_json)
    with pytest.raises(store_mod.EventError) as info:
        store.search()
    assert info.value.reason == "bad_upstream_response"
    assert SECRET not in str(info.value)


def test_upstream_errors_redact_key_and_url(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, ticketmaster_api_key=SECRET)
    store = store_mod.EventStore(services)

    for code, expected in (
        (400, "HTTP 400"),
        (401, "HTTP 401"),
        (403, "HTTP 403"),
        (404, "HTTP 404"),
        (429, "HTTP 429"),
        (500, "HTTP 500"),
    ):
        def fake_urlopen(request, timeout=None, c=code):
            raise urllib.error.HTTPError(
                request.full_url,
                c,
                "Error",
                {},
                io.BytesIO(b'{"fault":{"faultstring":"upstream detail"}}'),
            )

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
        with pytest.raises(store_mod.EventError) as info:
            store.search(city="Toronto")
        message = str(info.value)
        assert info.value.reason == "http"
        assert info.value.status == code
        assert expected in message
        assert SECRET not in message
        assert "app.ticketmaster.com" not in message
        assert "apikey=" not in message
        assert "upstream detail" not in message
        if code in (401, 403):
            assert "API key" in message
        if code == 429:
            assert "rate limited" in message
        if code == 400:
            assert "search filters" in message

    def fake_timeout(request, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_timeout)
    with pytest.raises(store_mod.EventError) as info:
        store.detail("G5diZfkn0B-bh")
    assert info.value.reason == "network"
    assert SECRET not in str(info.value)
    assert "app.ticketmaster.com" not in str(info.value)

    def fake_oserror(request, timeout=None):
        raise TimeoutError("slow")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_oserror)
    with pytest.raises(store_mod.EventError) as info:
        store.venues(city="Toronto")
    assert info.value.reason == "network"
    assert "TimeoutError" in str(info.value)

    def leaky_fetcher(url, headers):
        raise RuntimeError(f"boom {url}")

    leaky = store_mod.EventStore(services, fetcher=leaky_fetcher)
    with pytest.raises(store_mod.EventError) as info:
        leaky.search(city="Toronto")
    assert info.value.reason == "network"
    assert "RuntimeError" in str(info.value)
    assert SECRET not in str(info.value)
    assert "app.ticketmaster.com" not in str(info.value)

    def event_error_fetcher(url, headers):
        raise store_mod.EventError(f"leak {SECRET} at {url}", reason="http")

    leaky2 = store_mod.EventStore(services, fetcher=event_error_fetcher)
    with pytest.raises(store_mod.EventError) as info:
        leaky2.detail("G5diZfkn0B-bh")
    assert info.value.reason == "http"
    assert SECRET not in str(info.value)
    assert "[redacted]" in str(info.value)


def test_tool_boundaries_return_toolerror(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    monkeypatch.delenv("TICKETMASTER_API_KEY", raising=False)
    services = _services(tmp_path, ticketmaster_api_key=SECRET)

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    searched = tools_mod.search(services, tools_mod.SearchParams(city="Toronto"))
    assert isinstance(searched, ToolError)
    assert searched.details["reason"] == "error"
    assert "RuntimeError" in searched.message
    assert SECRET not in searched.message

    detail = tools_mod.detail(services, tools_mod.DetailParams(id="G5diZfkn0B-bh"))
    assert isinstance(detail, ToolError)
    assert detail.details["reason"] == "error"
    assert "RuntimeError" in detail.message

    venues = tools_mod.venues(services, tools_mod.VenuesParams(city="Toronto"))
    assert isinstance(venues, ToolError)
    assert venues.details["reason"] == "error"
    assert "RuntimeError" in venues.message

    with pytest.raises(Exception):
        tools_mod.SearchParams(limit=51)
    with pytest.raises(Exception):
        tools_mod.SearchParams(limit=0)
    with pytest.raises(Exception):
        tools_mod.SearchParams(page=-1)
    with pytest.raises(Exception):
        tools_mod.SearchParams(country="USA")
    with pytest.raises(Exception):
        tools_mod.DetailParams(id="")
    with pytest.raises(Exception):
        tools_mod.DetailParams(id="x" * 65)
    with pytest.raises(Exception):
        tools_mod.VenuesParams(limit=51)
    with pytest.raises(Exception):
        tools_mod.VenuesParams(page=1000)


def test_cli_registration_status_errors_and_formatting(tmp_path, monkeypatch):
    module = load_package()
    cli_mod = submodule("cli")
    monkeypatch.delenv("TICKETMASTER_API_KEY", raising=False)
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="event-scout", services=services)

    root_cmd = _cli_handler(module, "event")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    for command in (
        "eva event status",
        "eva event search",
        "eva event detail",
        "eva event venues",
    ):
        assert command in root_result.text

    status_cmd = _cli_handler(module, "event status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "Event Scout" in status_result.text
    assert "not configured" in status_result.text
    assert "app.ticketmaster.com/discovery/v2/" in status_result.text
    assert "limit ≤ 50" in status_result.text
    status_json = json.loads(status_cmd(ctx, {"json": True}).text)
    assert status_json["key_configured"] is False

    search_cmd = _cli_handler(module, "event search")
    no_key = search_cmd(ctx, {"city": "Toronto"})
    assert no_key.status == 1 and no_key.text.startswith("✗")
    assert "API key not configured" in no_key.text
    bad_date = search_cmd(ctx, {"city": "Toronto", "start_date": "2027/01/01"})
    assert bad_date.status == 1 and bad_date.text.startswith("✗")
    assert "start_date" in bad_date.text
    bad_limit = search_cmd(ctx, {"city": "Toronto", "limit": 51})
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
    assert "limit" in bad_limit.text

    detail_cmd = _cli_handler(module, "event detail")
    no_id = detail_cmd(ctx, {})
    assert no_id.status == 1 and no_id.text.startswith("✗")
    assert "--id is required" in no_id.text
    no_key_detail = detail_cmd(ctx, {"id": "G5diZfkn0B-bh"})
    assert no_key_detail.status == 1 and no_key_detail.text.startswith("✗")
    assert "API key not configured" in no_key_detail.text

    venues_cmd = _cli_handler(module, "event venues")
    no_filter = venues_cmd(ctx, {})
    assert no_filter.status == 1 and no_filter.text.startswith("✗")
    assert "--keyword or --city is required" in no_filter.text
    no_key_venues = venues_cmd(ctx, {"city": "Toronto"})
    assert no_key_venues.status == 1 and no_key_venues.text.startswith("✗")
    assert "API key not configured" in no_key_venues.text

    search_payload = {
        "ok": True,
        "count": 1,
        "query": {
            "keyword": "Radiohead",
            "city": "Toronto",
            "state": "ON",
            "country": "CA",
            "classification": "Music",
            "start_date": "2027-07-01",
            "end_date": "2027-07-31",
            "limit": 10,
            "page": 0,
        },
        "fetched_at": "2027-01-02T00:00:00Z",
        "events": [
            {
                "id": "G5diZfkn0B-bh",
                "name": "Radiohead: Live in Toronto",
                "classification": "Music",
                "date_local": "2027-07-27",
                "time_local": "19:30:00",
                "status": "onsale",
                "venue": {
                    "name": "Rogers Centre",
                    "city": "Toronto",
                    "state": "ON",
                    "country": "CA",
                },
                "price_range": {
                    "min": 80.5,
                    "max": 250,
                    "currency": "CAD",
                    "type": "standard",
                },
                "url": "https://www.ticketmaster.com/event/G5diZfkn0B-bh",
            }
        ],
        "attribution": "Event data provided by Ticketmaster",
        "note": "Confirm on the official venue or ticket link.",
    }
    empty_payload = {
        "ok": True,
        "count": 0,
        "query": {"city": "Nowhere", "limit": 20, "page": 0},
        "fetched_at": "2027-01-02T00:00:00Z",
        "events": [],
        "attribution": "Event data provided by Ticketmaster",
        "note": "No events matched this search.",
    }
    detail_payload = {
        "ok": True,
        "event": {
            "id": "G5diZfkn0B-bh",
            "name": "Radiohead: Live in Toronto",
            "classification": "Music",
            "date_local": "2027-07-27",
            "time_local": "19:30:00",
            "date_utc": "2027-07-27T23:30:00Z",
            "timezone": "America/Toronto",
            "status": "rescheduled",
            "venue": {
                "name": "Rogers Centre",
                "address": "1 Blue Jays Way",
                "city": "Toronto",
                "state": "ON",
                "country": "CA",
                "lat": 43.6414,
                "lon": -79.3894,
            },
            "description": "A live show in Toronto.",
            "info": "Doors open at 18:30.",
            "please_note": "No large bags.",
            "attractions": [{"name": "Radiohead"}],
            "price_ranges": [
                {"min": 80.5, "max": 250, "currency": "CAD"},
            ],
            "url": "https://www.ticketmaster.com/event/G5diZfkn0B-bh",
            "image": "https://img.example/detail-big.jpg",
        },
        "attribution": "Event data provided by Ticketmaster",
        "note": "Confirm on the official venue or ticket link.",
    }
    venues_payload = {
        "ok": True,
        "count": 1,
        "query": {"keyword": "Rogers", "city": "Toronto", "limit": 5, "page": 0},
        "fetched_at": "2027-01-02T00:00:00Z",
        "venues": [
            {
                "id": "KovZpZA7AAEA",
                "name": "Rogers Centre",
                "address": "1 Blue Jays Way",
                "city": "Toronto",
                "state": "ON",
                "country": "CA",
                "lat": 43.6414,
                "lon": -79.3894,
                "url": "https://www.ticketmaster.ca/venue/123",
                "upcoming_events": 50,
            }
        ],
        "attribution": "Event data provided by Ticketmaster",
        "note": "Confirm on the official venue or ticket link.",
    }

    class _DummyStore:
        def __init__(self, services=None):
            self.services = services

        def status(self):
            return {
                "ok": True,
                "key_configured": True,
                "key_source": "settings",
                "base_url": "https://app.ticketmaster.com/discovery/v2/",
                "settings": {"request_timeout_seconds": 15},
                "limits": {"search_limit_max": 50, "deep_paging_max_items": 1000},
            }

        def search(self, **kwargs):
            if kwargs.get("keyword") == "raise":
                raise submodule("store").EventError("boom", reason="http")
            if kwargs.get("keyword") == "empty":
                return empty_payload
            return search_payload

        def detail(self, event_id):
            if event_id == "missing":
                raise submodule("store").EventError("no such event", reason="not_found")
            return detail_payload

        def venues(self, **kwargs):
            if kwargs.get("keyword") == "raise":
                raise submodule("store").EventError("boom", reason="http")
            return venues_payload

    monkeypatch.setattr(cli_mod, "EventStore", _DummyStore)

    status_text = status_cmd(ctx, {}).text
    assert "key configured (settings)" in status_text
    assert "times out" not in status_text
    assert "timeout 15s" in status_text

    search_text = search_cmd(
        ctx,
        {
            "keyword": "Radiohead",
            "city": "Toronto",
            "state": "ON",
            "country": "CA",
            "classification": "Music",
            "start_date": "2027-07-01",
            "end_date": "2027-07-31",
            "limit": 10,
            "page": 0,
        },
    ).text
    assert "1 event(s)" in search_text
    assert "keyword=Radiohead" in search_text and "city=Toronto" in search_text
    assert "2027-07-27 19:30:00 — Radiohead: Live in Toronto" in search_text
    assert "venue: Rogers Centre, Toronto, ON, CA" in search_text
    assert "price: 80.5–250 CAD" in search_text
    assert "tickets: https://www.ticketmaster.com/event/G5diZfkn0B-bh" in search_text
    assert "Event data provided by Ticketmaster" in search_text
    search_json = json.loads(
        search_cmd(
            ctx,
            {"keyword": "Radiohead", "city": "Toronto", "json": True},
        ).text
    )
    assert search_json["count"] == 1

    empty_text = search_cmd(ctx, {"keyword": "empty"}).text
    assert "No events matched this search" in empty_text
    error = search_cmd(ctx, {"keyword": "raise"})
    assert error.status == 1 and error.text == "✗ boom"

    detail_text = detail_cmd(ctx, {"id": "G5diZfkn0B-bh"}).text
    assert "Radiohead: Live in Toronto (G5diZfkn0B-bh)" in detail_text
    assert "description: A live show in Toronto." in detail_text
    assert "info: Doors open at 18:30." in detail_text
    assert "note: No large bags." in detail_text
    assert "attractions: Radiohead" in detail_text
    assert "price: 80.5–250 CAD" in detail_text
    assert "tickets: https://www.ticketmaster.com/event/G5diZfkn0B-bh" in detail_text
    assert "image: https://img.example/detail-big.jpg" in detail_text
    detail_json = json.loads(detail_cmd(ctx, {"id": "G5diZfkn0B-bh", "json": True}).text)
    assert detail_json["event"]["id"] == "G5diZfkn0B-bh"
    detail_error = detail_cmd(ctx, {"id": "missing"})
    assert detail_error.status == 1 and detail_error.text == "✗ no such event"

    venues_text = venues_cmd(ctx, {"keyword": "Rogers", "city": "Toronto", "limit": 5}).text
    assert "1 venue(s)" in venues_text
    assert "Rogers Centre (KovZpZA7AAEA)" in venues_text
    assert "1 Blue Jays Way, Toronto, ON, CA" in venues_text
    assert "location: 43.6414, -79.3894" in venues_text
    assert "upcoming events: 50" in venues_text
    venues_json = json.loads(
        venues_cmd(ctx, {"keyword": "Rogers", "city": "Toronto", "json": True}).text
    )
    assert venues_json["venues"][0]["id"] == "KovZpZA7AAEA"
    venues_error = venues_cmd(ctx, {"keyword": "raise"})
    assert venues_error.status == 1 and venues_error.text == "✗ boom"


def test_cli_search_passes_all_arguments(tmp_path, monkeypatch):
    module = load_package()
    cli_mod = submodule("cli")
    ctx = CliContext(
        plugin_id="event-scout",
        services=_services(tmp_path),
    )
    seen = {}

    class _CaptureStore:
        def __init__(self, services=None):
            pass

        def search(self, **kwargs):
            seen["search"] = kwargs
            return {
                "ok": True,
                "count": 0,
                "query": {"limit": 3, "page": 1},
                "fetched_at": "2027-01-02T00:00:00Z",
                "events": [],
                "attribution": "Event data provided by Ticketmaster",
                "note": "No events matched this search.",
            }

        def venues(self, **kwargs):
            seen["venues"] = kwargs
            return {
                "ok": True,
                "count": 0,
                "query": {"limit": 3, "page": 1},
                "fetched_at": "2027-01-02T00:00:00Z",
                "venues": [],
                "attribution": "Event data provided by Ticketmaster",
                "note": "No venues matched this search.",
            }

    monkeypatch.setattr(cli_mod, "EventStore", _CaptureStore)
    search_cmd = _cli_handler(module, "event search")
    result = search_cmd(
        ctx,
        {
            "keyword": "rock",
            "city": "Toronto",
            "state": "ON",
            "country": "CA",
            "classification": "music",
            "start_date": "2027-02-01",
            "end_date": "2027-02-28",
            "limit": 3,
            "page": 1,
        },
    )
    assert result.status == 0
    assert seen["search"] == {
        "keyword": "rock",
        "city": "Toronto",
        "state": "ON",
        "country": "CA",
        "classification": "music",
        "start_date": "2027-02-01",
        "end_date": "2027-02-28",
        "limit": 3,
        "page": 1,
    }

    venues_cmd = _cli_handler(module, "event venues")
    venues_result = venues_cmd(
        ctx, {"keyword": "Rogers", "city": "Toronto", "limit": 3, "page": 1}
    )
    assert venues_result.status == 0
    assert seen["venues"] == {
        "keyword": "Rogers",
        "city": "Toronto",
        "limit": 3,
        "page": 1,
    }
