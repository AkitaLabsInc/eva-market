"""NASCAR Desk: manifest, schedule, race, standings, CLI and errors (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from nascar_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()


def _race(race_id, name, track, when, **extra):
    row = {
        "race_id": race_id,
        "series_id": 1,
        "race_season": 2027,
        "race_name": name,
        "track_name": track,
        "date_scheduled": when,
        "race_date": when,
        "scheduled_laps": 70,
        "scheduled_distance": 175,
        "television_broadcaster": "FS1",
        "radio_broadcaster": "MRN",
        "inspection_complete": False,
    }
    row.update(extra)
    return row


SCHEDULE_2027_CUP = [
    _race(5697, "Wheatley Vodka Clash", "Daytona International Speedway", "2027-02-13T00:00:00"),
    _race(
        5700,
        "Daytona 500",
        "Daytona International Speedway",
        "2027-02-21T00:00:00",
        scheduled_laps=200,
        scheduled_distance=500,
        television_broadcaster="FOX",
    ),
    _race(5736, "NASCAR Cup Series Championship Race", "Phoenix Raceway", "2027-11-14T00:00:00"),
]

SCHEDULE_2027_XFINITY = [
    {
        "race_id": 5737,
        "series_id": 2,
        "race_season": 2027,
        "race_name": "United Rentals 300",
        "track_name": "Daytona International Speedway",
        "date_scheduled": "2027-02-20T00:00:00",
        "scheduled_laps": 120,
        "scheduled_distance": 300,
        "television_broadcaster": "CW",
        "radio_broadcaster": "MRN",
        "inspection_complete": False,
    }
]

SCHEDULE_2027_TRUCKS = [
    {
        "race_id": 5770,
        "series_id": 3,
        "race_season": 2027,
        "race_name": "NASCAR FedEx Freight Truck Series Race at Daytona",
        "track_name": "Daytona International Speedway",
        "date_scheduled": "2027-02-19T00:00:00",
        "scheduled_laps": 100,
        "scheduled_distance": 250,
        "inspection_complete": False,
    }
]

SCHEDULE_2026_CUP = [
    {
        "race_id": 5593,
        "series_id": 1,
        "race_season": 2026,
        "race_name": "Cook Out Clash at Bowman Gray",
        "track_name": "Bowman Gray Stadium",
        "date_scheduled": "2026-02-01T20:00:00",
        "scheduled_laps": 200,
        "scheduled_distance": 50.6,
        "television_broadcaster": "FOX",
        "radio_broadcaster": "MRN",
        "inspection_complete": True,
    },
    {
        "race_id": 5601,
        "series_id": 1,
        "race_season": 2026,
        "race_name": "NASCAR Cup Series Championship Race",
        "track_name": "Homestead-Miami Speedway",
        "date_scheduled": "2026-11-08T15:00:00",
        "scheduled_laps": 267,
        "scheduled_distance": 400.5,
        "television_broadcaster": "NBC",
        "radio_broadcaster": "MRN",
        "inspection_complete": True,
    },
]

FEED_5601 = {
    "weekend_race": [
        {
            "race_id": 5601,
            "series_id": 1,
            "race_season": 2026,
            "race_name": "NASCAR Cup Series Championship Race",
            "track_name": "Homestead-Miami Speedway",
            "date_scheduled": "2026-11-08T15:00:00",
            "scheduled_laps": 267,
            "scheduled_distance": 400.5,
            "television_broadcaster": "NBC",
            "radio_broadcaster": "MRN",
            "inspection_complete": True,
            "results": [
                {
                    "finishing_position": 2,
                    "starting_position": 3,
                    "car_number": "45",
                    "driver_fullname": "Tyler Reddick",
                    "team_name": "23XI Racing",
                    "car_make": "Toyota",
                    "laps_led": 2,
                    "finishing_status": "Running",
                    "points_earned": 52,
                },
                {
                    "finishing_position": 1,
                    "starting_position": 9,
                    "car_number": "12",
                    "driver_fullname": "Ryan Blaney",
                    "team_name": "Team Penske",
                    "car_make": "Ford",
                    "laps_led": 7,
                    "finishing_status": "Running",
                    "points_earned": 71,
                },
                {
                    "finishing_position": 3,
                    "starting_position": None,
                    "car_number": "20",
                    "driver_fullname": "Christopher Bell",
                    "team_name": "Joe Gibbs Racing",
                    "car_make": "Toyota",
                    "laps_led": 12,
                    "finishing_status": "Running",
                    "points_earned": 40,
                },
                "junk",
            ],
        }
    ],
    "weekend_runs": [],
}

FEED_5697 = {
    "weekend_race": [
        {
            "race_id": 5697,
            "series_id": 1,
            "race_season": 2027,
            "race_name": "Wheatley Vodka Clash",
            "track_name": "Daytona International Speedway",
            "date_scheduled": "2027-02-13T00:00:00",
            "scheduled_laps": 70,
            "scheduled_distance": 175,
            "inspection_complete": False,
            "results": [],
        }
    ],
    "weekend_runs": [],
}

STANDINGS_2026_CUP = [
    {
        "position": 2,
        "driver_name": "Christopher Bell",
        "points": 2452,
        "delta_leader": -49,
        "wins": 1,
        "top_5": 16,
        "top_10": 20,
        "poles": 1,
        "starts": 36,
        "laps_led": 841,
        "dnf": 5,
        "playoff_points": 0,
        "playoff_rank": 2,
        "driver_id": 4153,
    },
    {
        "position": 1,
        "driver_name": "Kyle Larson",
        "points": 2501,
        "delta_leader": 0,
        "wins": 3,
        "top_5": 15,
        "top_10": 21,
        "poles": 2,
        "starts": 36,
        "laps_led": 1238,
        "dnf": 4,
        "playoff_points": 0,
        "playoff_rank": 1,
        "driver_id": 4030,
    },
    {
        "position": 3,
        "driver_name": "Denny Hamlin",
        "points": 2445,
        "delta_leader": -56,
        "wins": 4,
        "top_5": 16,
        "top_10": 24,
        "poles": 7,
        "starts": 36,
        "laps_led": 1120,
        "dnf": 0,
        "playoff_points": 0,
        "playoff_rank": 3,
        "driver_id": 1361,
    },
    "junk",
]

STANDINGS_2026_XFINITY = [
    {"position": 1, "driver_name": "Justin Allgaier", "points": 2477, "delta_leader": 0, "wins": 6, "driver_id": 4001}
]


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _routes():
    return {
        "2027/1/race_list_basic.json": SCHEDULE_2027_CUP,
        "2027/2/race_list_basic.json": SCHEDULE_2027_XFINITY,
        "2027/3/race_list_basic.json": SCHEDULE_2027_TRUCKS,
        "2026/1/race_list_basic.json": SCHEDULE_2026_CUP,
        "2026/2/race_list_basic.json": [
            {
                "race_id": 5639,
                "series_id": 2,
                "race_season": 2026,
                "race_name": "NASCAR O'Reilly Auto Parts Series Championship Race",
                "track_name": "Homestead-Miami Speedway",
                "date_scheduled": "2026-11-07T17:00:00",
                "inspection_complete": True,
            }
        ],
        "2026/3/race_list_basic.json": [],
        "2026/1/5601/weekend-feed.json": FEED_5601,
        "2027/1/5697/weekend-feed.json": FEED_5697,
        "2027/1/5601/weekend-feed.json": "HTTP403",
        "999999/weekend-feed.json": "HTTP403",
        "2027/1/points-feed.json": STANDINGS_2026_CUP,
        "2026/1/points-feed.json": STANDINGS_2026_CUP,
        "2026/1/final/1-drivers-points.json": STANDINGS_2026_CUP,
        "2026/2/points-feed.json": STANDINGS_2026_XFINITY,
    }


def _missing(store_mod, status=403):
    return store_mod.NascarError(f"NASCAR: HTTP {status}.", reason="http", status=status)


def _fetcher(store_mod, routes=None):
    routes = _routes() if routes is None else routes
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if value == "HTTP403":
                    raise _missing(store_mod, 403)
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return value(url)
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(store_mod, tmp_path, routes=None, **settings):
    fetch, calls = _fetcher(store_mod, routes)
    return store_mod.NascarStore(_services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW), calls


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
    assert names == ["nascar_race", "nascar_schedule", "nascar_standings", "nascar_status"]
    assert all(tool.toolset == "nascar-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: nascar-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert "requires_hermes: \">=1.1.0\"" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "cf.nascar.com" in text
    assert "/cacher/{season}/{series_id}/race_list_basic.json" in text
    assert "weekend-feed.json" in text
    assert "nascar_news" not in text.split("provides_tools:")[1].split("provides_hooks:")[0]
    assert (ROOT / "README.md").is_file()
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()
    cli_names = sorted(
        item.name for item in module.plugin.extensions if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["nascar", "nascar race", "nascar schedule", "nascar standings", "nascar status"]


def test_status_no_network(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=9)

    def fetch(url, headers):
        raise AssertionError("status must not fetch")

    store = store_mod.NascarStore(services, fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "nascar-desk"
    assert status["version"] == "0.1.0"
    assert status["checked_at"] == "2027-01-02T16:00:00Z"
    assert status["source"] == "NASCAR public cacher JSON (cf.nascar.com)"
    assert status["verified"] is True
    assert status["verified_at"] == "2027-01-02"
    assert status["base_url"] == "https://cf.nascar.com/cacher"
    assert status["default_season"] == 2027
    assert status["timeout_seconds"] == 9.0
    assert status["settings"] == {"request_timeout_seconds": 9.0}
    series = {row["key"]: row for row in status["series"]}
    assert series["cup"]["series_id"] == 1
    assert series["xfinity"]["series_id"] == 2
    assert series["trucks"]["series_id"] == 3
    assert "race_list_basic.json" in status["endpoints"]["schedule"]
    assert "weekend-feed.json" in status["endpoints"]["race_results"]
    assert "points-feed.json" in status["endpoints"]["standings"]
    assert "drivers-points.json" in status["endpoints"]["standings_final"]
    assert status["limits"]["max_limit"] == 100
    assert status["limits"]["standings_default"] == 20
    assert any("unofficial" in c.lower() for c in status["caveats"])
    assert any("2027/1" in note for note in status["verified_notes"])
    assert "403" in status["omitted_tools"]["nascar_news"]
    assert "live" in status["omitted_tools"]["live_timing"].lower()


def test_schedule_series_and_normalization(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(store_mod, tmp_path)
    result = store.schedule()
    assert result["ok"] is True
    assert result["series"] == "cup"
    assert result["series_id"] == 1
    assert result["season"] == 2027
    assert result["count"] == 3
    first = result["races"][0]
    assert first == {
        "race_id": 5697,
        "name": "Wheatley Vodka Clash",
        "track": "Daytona International Speedway",
        "date_scheduled": "2027-02-13T00:00:00",
        "tv": "FS1",
        "radio": "MRN",
        "laps": 70,
        "distance": 175,
        "status": "upcoming",
    }
    assert result["races"][1]["distance"] == 500
    assert result["races"][1]["tv"] == "FOX"
    assert calls[0][0] == "https://cf.nascar.com/cacher/2027/1/race_list_basic.json"
    assert calls[0][1]["User-Agent"].startswith("EvaNascarDesk/0.1.0")
    assert calls[0][1]["Accept"] == "application/json"

    xfinity = store.schedule(series="xfinity", season=2027)
    assert xfinity["series"] == "xfinity" and xfinity["series_id"] == 2
    assert xfinity["races"][0]["race_id"] == 5737
    assert xfinity["races"][0]["tv"] == "CW"
    assert xfinity["races"][0]["distance"] == 300

    trucks = store.schedule(series="TRUCKS")
    assert trucks["series"] == "trucks" and trucks["series_id"] == 3
    assert trucks["races"][0]["race_id"] == 5770

    # Aliases
    assert store.schedule(series="2", season=2027)["series"] == "xfinity"
    assert store.schedule(series="truck", season=2027)["series"] == "trucks"

    season_2026 = store.schedule(season=2026)
    assert season_2026["season"] == 2026
    assert season_2026["races"][0]["status"] == "completed"
    assert season_2026["races"][1]["distance"] == 400.5

    with pytest.raises(store_mod.NascarError) as info:
        store.schedule(series="formula1")
    assert info.value.reason == "invalid_series"
    for bad in (1999, 2040, True):
        with pytest.raises(store_mod.NascarError) as info:
            store.schedule(season=bad)
        assert info.value.reason == "invalid_season"


def test_schedule_default_fallback_and_missing(tmp_path):
    store_mod = submodule("store")
    routes = {
        "2027/1/race_list_basic.json": "HTTP403",
        "2026/1/race_list_basic.json": SCHEDULE_2026_CUP,
    }
    store, _ = _store(store_mod, tmp_path, routes)
    result = store.schedule()
    assert result["season"] == 2026
    assert "not published; showing 2026" in result["note"]

    store2, _ = _store(store_mod, tmp_path, {"2026/3/race_list_basic.json": "HTTP403"})
    with pytest.raises(store_mod.NascarError) as info:
        store2.schedule(series="trucks", season=2026)
    assert info.value.reason == "not_found" and info.value.status == 403

    empty, _ = _store(store_mod, tmp_path, {"2026/3/race_list_basic.json": []})
    result = empty.schedule(series="trucks", season=2026)
    assert result["count"] == 0 and "No races are listed" in result["note"]


def test_race_by_id_latest_and_normalization(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(store_mod, tmp_path)
    result = store.race(series="cup", race_id=5601, season=2026)
    assert result["ok"] is True
    assert result["season"] == 2026
    assert result["race_id"] == 5601
    assert result["name"] == "NASCAR Cup Series Championship Race"
    assert result["track"] == "Homestead-Miami Speedway"
    assert result["date_scheduled"] == "2026-11-08T15:00:00"
    assert result["tv"] == "NBC" and result["radio"] == "MRN"
    assert result["laps"] == 267 and result["distance"] == 400.5
    assert result["status"] == "completed"
    assert result["results_provisional"] is False
    assert result["winner"] == "Ryan Blaney"
    assert result["count"] == 3 and result["total"] == 3
    assert result["source_url"].endswith("/cacher/2026/1/5601/weekend-feed.json")
    assert [row["finish"] for row in result["results"]] == [1, 2, 3]
    assert result["results"][0] == {
        "finish": 1,
        "driver": "Ryan Blaney",
        "number": "12",
        "team": "Team Penske",
        "manufacturer": "Ford",
        "start": 9,
        "laps_led": 7,
        "status": "Running",
        "points": 71,
    }
    assert result["results"][2]["driver"] == "Christopher Bell"
    assert "start" not in result["results"][2]

    # race_id without season auto-detects across years (2027 is a 403, then 2026).
    auto = store.race(series="cup", race_id=5601)
    assert auto["season"] == 2026 and auto["race_id"] == 5601
    assert any("2027/1/5601/weekend-feed.json" in url for url, _ in calls)

    # limit slices rows but total reflects the full field.
    limited = store.race(race_id=5601, season=2026, limit=1)
    assert limited["count"] == 1 and limited["total"] == 3
    assert limited["results"][0]["finish"] == 1

    # latest: 2027 has no past races -> falls back to 2026 and picks race 5601.
    latest = store.race()
    assert latest["season"] == 2026
    assert latest["race_id"] == 5601
    assert latest["count"] == 3
    assert "No completed 2027 cup race yet" in latest["note"]
    assert "latest completed race from 2026" in latest["note"]

    # Future race returns an empty results list, not an error.
    future = store.race(race_id=5697, season=2027)
    assert future["status"] == "scheduled"
    assert future["results"] == []
    assert future["results_provisional"] is False
    assert future["count"] == 0 and future["total"] == 0
    assert "No results have been published" in future["note"]

    # Latest within the explicit future season: no past race -> not_found.
    with pytest.raises(store_mod.NascarError) as info:
        store.race(season=2027, latest=True)
    assert info.value.reason == "not_found"

    with pytest.raises(store_mod.NascarError) as info:
        store.race(race_id=999999)
    assert info.value.reason == "not_found"
    with pytest.raises(store_mod.NascarError) as info:
        store.race(race_id=5601, season=2027)
    assert info.value.reason == "not_found"
    for bad in (0, -5, True):
        with pytest.raises(store_mod.NascarError) as info:
            store.race(race_id=bad)
        assert info.value.reason == "invalid_race_id"
    for bad in (0, 101, True):
        with pytest.raises(store_mod.NascarError) as info:
            store.race(race_id=5601, season=2026, limit=bad)
        assert info.value.reason == "invalid_limit"


def test_race_provisional_and_pending(tmp_path):
    store_mod = submodule("store")
    feed = json.loads(json.dumps(FEED_5601))
    feed["weekend_race"][0]["inspection_complete"] = False
    routes = {
        "2026/1/race_list_basic.json": SCHEDULE_2026_CUP,
        "2026/1/5601/weekend-feed.json": feed,
    }
    store, _ = _store(store_mod, tmp_path, routes)
    result = store.race(race_id=5601, season=2026)
    assert result["status"] == "provisional"
    assert result["results_provisional"] is True
    assert "provisional" in result["note"].lower()

    # A past race whose feed has no results becomes pending_results.
    pending_feed = json.loads(json.dumps(FEED_5697))
    pending_feed["weekend_race"][0]["race_id"] = 5600
    pending_feed["weekend_race"][0]["date_scheduled"] = "2026-11-01T15:00:00"
    routes2 = {
        "2026/1/race_list_basic.json": [
            {
                "race_id": 5600,
                "race_name": "Pending 500",
                "track_name": "Somewhere",
                "date_scheduled": "2026-11-01T15:00:00",
                "inspection_complete": False,
            }
        ],
        "2026/1/5600/weekend-feed.json": pending_feed,
    }
    store2, _ = _store(store_mod, tmp_path, routes2)
    pending = store2.race(race_id=5600, season=2026)
    assert pending["status"] == "pending_results"
    assert pending["results"] == []
    assert "No results have been published" in pending["note"]


def test_standings_default_fallback_explicit_and_kinds(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(store_mod, tmp_path)

    # Default on 2027-01-02: 2027 has not started -> 2026 final standings with note.
    result = store.standings()
    assert result["season"] == 2026
    assert result["kind"] == "drivers"
    assert result["count"] == 3 and result["total"] == 3
    assert "2027 cup season has not started yet" in result["note"]
    assert "showing 2026 final driver standings" in result["note"]
    assert result["standings"][0] == {
        "position": 1,
        "driver": "Kyle Larson",
        "driver_id": 4030,
        "points": 2501,
        "behind_leader": 0,
        "wins": 3,
        "top_5": 15,
        "top_10": 21,
        "poles": 2,
        "starts": 36,
        "laps_led": 1238,
        "dnf": 4,
        "playoff_points": 0,
        "playoff_rank": 1,
    }
    assert result["standings"][1]["driver"] == "Christopher Bell"
    assert result["standings"][1]["behind_leader"] == 49
    assert result["standings"][2]["behind_leader"] == 56
    assert result["source_url"].endswith("/cacher/2026/1/points-feed.json")
    assert any("2027/1/race_list_basic.json" in url for url, _ in calls)
    assert not any("2027/1/points-feed.json" in url for url, _ in calls)

    # Explicit not-yet-started season: empty list, note, and the 2027 trap is not read.
    explicit, calls2 = _store(store_mod, tmp_path)
    empty = explicit.standings(season=2027)
    assert empty["season"] == 2027
    assert empty["standings"] == [] and empty["count"] == 0 and empty["total"] == 0
    assert "2027 cup season has not started yet" in empty["note"]
    assert "first race 2027-02-13T00:00:00" in empty["note"]
    assert "which is ignored" in empty["note"]
    assert any("2027/1/race_list_basic.json" in url for url, _ in calls2)
    assert not any("2027/1/points-feed.json" in url for url, _ in calls2)

    # Xfinity standings
    xf = store.standings(series="xfinity", season=2026)
    assert xf["series"] == "xfinity"
    assert xf["standings"][0]["driver"] == "Justin Allgaier"
    assert xf["standings"][0]["points"] == 2477

    # limit
    top1 = store.standings(season=2026, limit=1)
    assert top1["count"] == 1 and top1["total"] == 3
    assert len(top1["standings"]) == 1

    for bad in (0, 101, True):
        with pytest.raises(store_mod.NascarError) as info:
            store.standings(season=2026, limit=bad)
        assert info.value.reason == "invalid_limit"


def test_standings_final_fallback_and_unavailable(tmp_path):
    store_mod = submodule("store")
    routes = {
        "2026/1/race_list_basic.json": SCHEDULE_2026_CUP,
        "2026/1/points-feed.json": "HTTP403",
        "2026/1/final/1-drivers-points.json": STANDINGS_2026_CUP,
    }
    store, _ = _store(store_mod, tmp_path, routes)
    result = store.standings(season=2026)
    assert result["standings"][0]["driver"] == "Kyle Larson"
    assert result["source_url"].endswith("/final/1-drivers-points.json")

    routes_missing = {
        "2026/1/race_list_basic.json": SCHEDULE_2026_CUP,
        "2026/1/points-feed.json": "HTTP403",
        "2026/1/final/1-drivers-points.json": "HTTP403",
    }
    store2, _ = _store(store_mod, tmp_path, routes_missing)
    with pytest.raises(store_mod.NascarError) as info:
        store2.standings(season=2026)
    assert info.value.reason == "not_found" and info.value.status == 403

    # Empty standings payload -> empty list with note.
    store3, _ = _store(
        store_mod,
        tmp_path,
        {"2026/1/race_list_basic.json": SCHEDULE_2026_CUP, "2026/1/points-feed.json": []},
    )
    empty = store3.standings(season=2026)
    assert empty["count"] == 0 and empty["total"] == 0
    assert "No driver standings are published" in empty["note"]


def test_standings_schedule_unavailable_notes(tmp_path):
    store_mod = submodule("store")
    # No schedule for either 2027 or 2026, but standings available.
    routes = {
        "2027/1/race_list_basic.json": "HTTP403",
        "2026/1/race_list_basic.json": "HTTP403",
        "2027/1/points-feed.json": STANDINGS_2026_CUP,
    }
    store, _ = _store(store_mod, tmp_path, routes)
    result = store.standings()
    assert result["season"] == 2027
    assert result["standings"][0]["driver"] == "Kyle Larson"
    assert "Could not verify" in result["note"]

    # No completed prior season for fallback.
    routes2 = {
        "2027/1/race_list_basic.json": SCHEDULE_2027_CUP,
        "2026/1/race_list_basic.json": SCHEDULE_2027_CUP,  # still all future/no past
        "2025/1/race_list_basic.json": "HTTP403",
        "2024/1/race_list_basic.json": "HTTP403",
        "2023/1/race_list_basic.json": "HTTP403",
    }
    store2, _ = _store(store_mod, tmp_path, routes2)
    result2 = store2.standings()
    assert result2["standings"] == []
    assert "no completed prior season" in result2["note"]


def test_payload_errors_via_fetcher(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)

    for payload, reason in (
        (b"<html>nope</html>", "bad_upstream_response"),
        (b"   ", "bad_upstream_response"),
        (None, "bad_upstream_response"),
        (RuntimeError("boom"), "network"),
    ):
        def fetch(url, headers, _payload=payload):
            if isinstance(_payload, Exception):
                raise _payload
            return _payload

        store = store_mod.NascarStore(services, fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.NascarError) as info:
            store.schedule()
        assert info.value.reason == reason

    # Dict payloads are accepted directly (already decoded).
    store = store_mod.NascarStore(
        services, fetcher=lambda url, headers: SCHEDULE_2027_CUP, clock=lambda: NOW
    )
    assert store.schedule(season=2027)["count"] == 3

    # Bytes JSON are decoded.
    raw = json.dumps(SCHEDULE_2027_CUP).encode("utf-8")
    store_bytes = store_mod.NascarStore(
        services, fetcher=lambda url, headers: raw, clock=lambda: NOW
    )
    assert store_bytes.schedule(season=2027)["count"] == 3

    # Wrong top-level shape.
    store_wrong = store_mod.NascarStore(
        services, fetcher=lambda url, headers: {"races": []}, clock=lambda: NOW
    )
    with pytest.raises(store_mod.NascarError) as info:
        store_wrong.schedule(season=2027)
    assert info.value.reason == "bad_upstream_response"

    # Empty weekend_race list.
    store_empty = store_mod.NascarStore(
        services,
        fetcher=lambda url, headers: {"weekend_race": []},
        clock=lambda: NOW,
    )
    with pytest.raises(store_mod.NascarError) as info:
        store_empty.race(race_id=5601, season=2026)
    assert info.value.reason == "not_found"


def test_helpers_normalization_edges():
    store_mod = submodule("store")
    now_naive = datetime(2027, 1, 2, 16, 0)
    assert store_mod._to_int(True) is None
    assert store_mod._to_int(3.7) == 3
    assert store_mod._to_int("42") == 42
    assert store_mod._to_number(175) == 175
    assert store_mod._to_number(400.5) == 400.5
    assert store_mod._to_number(float("nan")) is None
    assert store_mod._clean("  a\t b \n") == "a b"
    assert store_mod._parse_dt("not-a-date") is None
    assert store_mod._parse_dt("2027-02-13T00:00:00") == datetime(2027, 2, 13)
    assert store_mod._parse_dt("2027-02-13T00:00:00Z") == datetime(2027, 2, 13)

    # Rows without a race_id are skipped; pending status derived from date.
    row = store_mod._norm_schedule_row(
        {"race_name": "no id"}, now_naive
    )
    assert row is None
    past = store_mod._norm_schedule_row(
        {"race_id": 1, "race_name": "Past", "date_scheduled": "2026-11-08T15:00:00"},
        now_naive,
    )
    assert past["status"] == "pending_results"
    assert "track" not in past and "tv" not in past

    results = store_mod._normalize_results(
        [
            {"finishing_position": None, "driver_fullname": "skip"},
            {"finishing_position": "2", "driver_fullname": " Two "},
            {"finishing_position": 1, "driver_fullname": ""},
        ]
    )
    assert [r["finish"] for r in results] == [1, 2]
    assert results[0]["driver"] == "Unknown driver"
    assert results[1]["driver"] == "Two"
    assert store_mod._normalize_standings([{"position": None}, {"position": 1, "driver_name": "X", "delta_leader": -5}]) == [
        {"position": 1, "driver": "X", "behind_leader": 5}
    ]


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    assert tools_mod.ScheduleParams().series == "cup"
    assert tools_mod.ScheduleParams().season is None
    assert tools_mod.RaceParams().race_id is None and tools_mod.RaceParams().latest is False
    assert tools_mod.RaceParams().limit is None
    assert tools_mod.StandingsParams().limit == 20
    with pytest.raises(Exception):
        tools_mod.ScheduleParams(season="2027")
    with pytest.raises(Exception):
        tools_mod.RaceParams(race_id="5601")
    with pytest.raises(Exception):
        tools_mod.StandingsParams(limit="20")

    def limited(self, *args, **kwargs):
        raise store_mod.NascarError("NASCAR race: HTTP 403.", reason="http", status=403)

    monkeypatch.setattr(store_mod.NascarStore, "race", limited)
    result = tools_mod.race(services, tools_mod.RaceParams(race_id=5601))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http"
    assert result.details["status"] == 403
    assert "403" in str(result.message)

    def invalid(self, *args, **kwargs):
        raise store_mod.NascarError("Unknown series 'x'.", reason="invalid_series")

    monkeypatch.setattr(store_mod.NascarStore, "schedule", invalid)
    bad = tools_mod.schedule(services, tools_mod.ScheduleParams(series="x"))
    assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_series"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for method_name, handler, args in (
        ("status", lambda: tools_mod.status(services), None),
        ("schedule", lambda: tools_mod.schedule(services, tools_mod.ScheduleParams()), None),
        ("race", lambda: tools_mod.race(services, tools_mod.RaceParams()), None),
        ("standings", lambda: tools_mod.standings(services, tools_mod.StandingsParams()), None),
    ):
        monkeypatch.setattr(store_mod.NascarStore, method_name, kaboom)
        generic = handler()
        assert isinstance(generic, ToolError)
        assert generic.details["reason"] == "internal_error"
        assert "RuntimeError" in str(generic.message)


def test_tool_handlers_success_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def fake_fetch(self, source, url):
        for marker, value in _routes().items():
            if marker in url:
                if value == "HTTP403":
                    raise _missing(store_mod, 403)
                return value
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.NascarStore, "_fetch_json", fake_fetch)
    monkeypatch.setattr(store_mod.NascarStore, "_year", lambda self: 2027)
    monkeypatch.setattr(
        store_mod.NascarStore,
        "_now_naive",
        lambda self: datetime(2027, 1, 2, 16, 0),
    )
    sched = tools_mod.schedule(services, tools_mod.ScheduleParams())
    assert sched["season"] == 2027 and sched["count"] == 3
    race = tools_mod.race(services, tools_mod.RaceParams(race_id=5601, season=2026))
    assert race["winner"] == "Ryan Blaney"
    standings = tools_mod.standings(services, tools_mod.StandingsParams())
    assert standings["season"] == 2026 and standings["count"] == 3
    status = tools_mod.status(services)
    assert status["ok"] is True and status["plugin"] == "nascar-desk"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    state = {"payload": SCHEDULE_2027_CUP, "captured": {}}

    def fake_urlopen(request, timeout=None):
        state["captured"] = {
            "url": request.full_url,
            "headers": {k.lower(): v for k, v in request.header_items()},
            "timeout": timeout,
            "method": request.get_method(),
        }
        return _FakeResponse(state["payload"])

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.NascarStore(services, clock=lambda: NOW)
    result = store.schedule(season=2027)
    assert result["count"] == 3
    captured = state["captured"]
    assert captured["url"] == "https://cf.nascar.com/cacher/2027/1/race_list_basic.json"
    assert captured["headers"]["user-agent"] == store_mod.USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    # URL building uses urlencode only for fixed endpoints; no user URLs are accepted.
    assert store_mod.USER_AGENT.startswith("EvaNascarDesk/")

    def http_error(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 403, "Forbidden", {}, io.BytesIO(b"<Error><Code>AccessDenied</Code></Error>")
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.NascarError) as info:
        store.schedule(season=2027)
    assert info.value.reason == "not_found" and info.value.status == 403
    assert "HTTP 403" in str(info.value)

    # _fetch_json itself surfaces the raw HTTP error as reason "http".
    with pytest.raises(store_mod.NascarError) as raw_http:
        store._fetch_json("test", "https://cf.nascar.com/cacher/2027/1/race_list_basic.json")
    assert raw_http.value.reason == "http" and raw_http.value.status == 403
    assert "AccessDenied" in str(raw_http.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.NascarError) as info:
        store.schedule(season=2027)
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.NascarError) as info:
        store.schedule(season=2027)
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"   "),
    )
    with pytest.raises(store_mod.NascarError) as info:
        store.schedule(season=2027)
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(SCHEDULE_2027_CUP),
    )
    with pytest.raises(store_mod.NascarError) as info:
        store.schedule(season=2027)
    assert info.value.reason == "too_large"

    with pytest.raises(store_mod.NascarError) as info:
        store._fetch_json("test", "http://cf.nascar.com/cacher/2027/1/race_list_basic.json")
    assert info.value.reason == "invalid_url"


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="nascar-desk", services=services)

    root_cmd = _cli_handler(module, "nascar")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva nascar status" in root_result.text
    assert "weekend-feed.json" in root_result.text

    status_cmd = _cli_handler(module, "nascar status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "NASCAR Desk 0.1.0" in status_result.text
    assert "cup=1" in status_result.text
    assert "omitted: nascar_news" in status_result.text
    json_status = status_cmd(ctx, {"json": True})
    assert json_status.status == 0
    parsed = json.loads(json_status.text)
    assert parsed["ok"] is True and parsed["plugin"] == "nascar-desk"

    def fake_fetch(self, source, url):
        for marker, value in _routes().items():
            if marker in url:
                if value == "HTTP403":
                    raise _missing(store_mod, 403)
                return value
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.NascarStore, "_fetch_json", fake_fetch)
    monkeypatch.setattr(store_mod.NascarStore, "_year", lambda self: 2027)
    monkeypatch.setattr(
        store_mod.NascarStore, "_now_naive", lambda self: datetime(2027, 1, 2, 16, 0)
    )

    schedule_cmd = _cli_handler(module, "nascar schedule")
    human = schedule_cmd(
        ctx, {"series": "cup", "season": None, "json": False}
    )
    assert human.status == 0
    assert "NASCAR Cup Series 2027: 3 race(s)" in human.text
    assert "Wheatley Vodka Clash" in human.text
    assert "upcoming" in human.text

    xf = schedule_cmd(ctx, {"series": "xfinity", "season": 2027, "json": True})
    assert xf.status == 0
    payload = json.loads(xf.text)
    assert payload["series"] == "xfinity" and payload["races"][0]["race_id"] == 5737

    bad_schedule = schedule_cmd(ctx, {"series": "cup", "season": 1999, "json": False})
    assert bad_schedule.status == 1 and bad_schedule.text.startswith("✗")

    race_cmd = _cli_handler(module, "nascar race")
    missing = race_cmd(
        ctx, {"series": "cup", "race_id": None, "latest": False, "season": 2027, "limit": None, "json": False}
    )
    assert missing.status == 1 and missing.text.startswith("✗")  # no past 2027 race

    race_human = race_cmd(
        ctx, {"series": "cup", "race_id": 5601, "latest": False, "season": 2026, "limit": None, "json": False}
    )
    assert race_human.status == 0
    assert "#5601 NASCAR Cup Series Championship Race" in race_human.text
    assert "P1  #12 Ryan Blaney" in race_human.text
    assert "Winner: Ryan Blaney" in race_human.text

    race_json = race_cmd(
        ctx, {"series": "cup", "race_id": 5697, "latest": False, "season": 2027, "limit": None, "json": True}
    )
    assert race_json.status == 0
    payload = json.loads(race_json.text)
    assert payload["status"] == "scheduled" and payload["results"] == []
    assert "No results published yet." in race_cmd(
        ctx, {"series": "cup", "race_id": 5697, "latest": False, "season": 2027, "limit": None, "json": False}
    ).text

    standings_cmd = _cli_handler(module, "nascar standings")
    standings_human = standings_cmd(
        ctx, {"series": "cup", "season": None, "limit": 20, "json": False}
    )
    assert standings_human.status == 0
    assert "2026 driver standings" in standings_human.text
    assert "1. Kyle Larson" in standings_human.text
    assert "2,501 pts" in standings_human.text
    assert "Note: The 2027 cup season has not started yet" in standings_human.text

    standings_json = standings_cmd(
        ctx, {"series": "cup", "season": 2026, "limit": 1, "json": True}
    )
    assert standings_json.status == 0
    payload = json.loads(standings_json.text)
    assert payload["count"] == 1 and payload["total"] == 3

    empty = standings_cmd(ctx, {"series": "cup", "season": 2027, "limit": 20, "json": False})
    assert empty.status == 0
    assert "No standings published yet." in empty.text

    def boom(self, *args, **kwargs):
        raise RuntimeError("exploded")

    monkeypatch.setattr(store_mod.NascarStore, "schedule", boom)
    failed = schedule_cmd(ctx, {"series": "cup", "season": 2026, "json": False})
    assert failed.status == 1 and failed.text.startswith("✗") and "RuntimeError" in failed.text
