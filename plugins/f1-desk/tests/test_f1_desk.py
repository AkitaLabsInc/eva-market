"""F1 Desk tests: manifest, normalization, tools, fetch_json and TestHost (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from f1_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)


def _services(tmp_path, **settings):
    merged = {"openf1_min_interval_seconds": 0}
    merged.update(settings)
    return FakeServices(profile_home=tmp_path, settings=merged).to_services()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


RACES_2027 = {
    "MRData": {
        "xmlns": "",
        "series": "f1",
        "url": "https://api.jolpi.ca/ergast/f1/2027/races.json",
        "limit": "100",
        "offset": "0",
        "total": "2",
        "RaceTable": {
            "season": "2027",
            "Races": [
                {
                    "season": "2027",
                    "round": "2",
                    "url": "https://en.wikipedia.org/wiki/2027_Saudi_Arabian_Grand_Prix",
                    "raceName": "Saudi Arabian Grand Prix",
                    "Circuit": {
                        "circuitId": "jeddah",
                        "url": "https://en.wikipedia.org/wiki/Jeddah_Corniche_Circuit",
                        "circuitName": "Jeddah Corniche Circuit",
                        "Location": {
                            "lat": "21.6319",
                            "long": "39.1044",
                            "locality": "Jeddah",
                            "country": "Saudi Arabia",
                        },
                    },
                    "date": "2027-03-21",
                    "time": "17:00:00Z",
                },
                {
                    "season": "2027",
                    "round": "1",
                    "url": "https://en.wikipedia.org/wiki/2027_Bahrain_Grand_Prix",
                    "raceName": "Bahrain Grand Prix",
                    "Circuit": {
                        "circuitId": "bahrain",
                        "url": "https://en.wikipedia.org/wiki/Bahrain_International_Circuit",
                        "circuitName": "Bahrain International Circuit",
                        "Location": {
                            "lat": "26.0325",
                            "long": "50.5106",
                            "locality": "Sakhir",
                            "country": "Bahrain",
                        },
                    },
                    "date": "2027-03-14",
                    "time": "15:00:00Z",
                    "FirstPractice": {"date": "2027-03-12", "time": "11:30:00Z"},
                    "Qualifying": {"date": "2027-03-13", "time": "16:00:00Z"},
                    "Sprint": {"date": "2027-03-13", "time": "12:00:00Z"},
                    "SprintQualifying": {"date": "2027-03-12", "time": "15:30:00Z"},
                },
            ],
        },
    }
}

STANDINGS_DRIVERS_2026 = {
    "MRData": {
        "StandingsTable": {
            "season": "2026",
            "round": "23",
            "StandingsLists": [
                {
                    "season": "2026",
                    "round": "23",
                    "DriverStandings": [
                        {
                            "position": "1",
                            "positionText": "1",
                            "points": "442",
                            "wins": "10",
                            "Driver": {
                                "driverId": "antonelli",
                                "permanentNumber": "12",
                                "code": "ANT",
                                "givenName": "Andrea Kimi",
                                "familyName": "Antonelli",
                                "nationality": "Italian",
                            },
                            "Constructors": [
                                {
                                    "constructorId": "mercedes",
                                    "name": "Mercedes",
                                    "nationality": "German",
                                }
                            ],
                        },
                        {
                            "position": "2",
                            "positionText": "2",
                            "points": "419.5",
                            "wins": "7",
                            "Driver": {
                                "driverId": "bezzecchi",
                                "permanentNumber": "72",
                                "code": "BEA",
                                "givenName": "Marco",
                                "familyName": "Bezzecchi",
                                "nationality": "Italian",
                            },
                            "Constructors": [
                                {
                                    "constructorId": "aprilia",
                                    "name": "Aprilia",
                                    "nationality": "Italian",
                                }
                            ],
                        },
                    ],
                }
            ],
        }
    }
}

STANDINGS_CONSTRUCTORS_2026 = {
    "MRData": {
        "StandingsTable": {
            "season": "2026",
            "round": "23",
            "StandingsLists": [
                {
                    "season": "2026",
                    "round": "23",
                    "ConstructorStandings": [
                        {
                            "position": "1",
                            "points": "736",
                            "wins": "13",
                            "Constructor": {
                                "constructorId": "mercedes",
                                "name": "Mercedes",
                                "nationality": "German",
                            },
                        }
                    ],
                }
            ],
        }
    }
}

STANDINGS_EMPTY_2027 = {
    "MRData": {
        "xmlns": "",
        "series": "f1",
        "url": "https://api.jolpi.ca/ergast/f1/2027/driverstandings.json",
        "limit": "100",
        "offset": "0",
        "total": "0",
        "StandingsTable": {"season": "2027", "round": None, "StandingsLists": []},
    }
}

RESULTS_2026_R1 = {
    "MRData": {
        "RaceTable": {
            "season": "2026",
            "round": "1",
            "Races": [
                {
                    "season": "2026",
                    "round": "1",
                    "url": "https://en.wikipedia.org/wiki/2026_Australian_Grand_Prix",
                    "raceName": "Australian Grand Prix",
                    "Circuit": {
                        "circuitId": "albert_park",
                        "url": "https://en.wikipedia.org/wiki/Albert_Park_Circuit",
                        "circuitName": "Albert Park Circuit",
                        "Location": {
                            "lat": "-37.8497",
                            "long": "144.968",
                            "locality": "Melbourne",
                            "country": "Australia",
                        },
                    },
                    "date": "2026-03-08",
                    "time": "04:00:00Z",
                    "Results": [
                        {
                            "number": "63",
                            "position": "1",
                            "positionText": "1",
                            "points": "25",
                            "Driver": {
                                "driverId": "russell",
                                "permanentNumber": "63",
                                "code": "RUS",
                                "url": "https://en.wikipedia.org/wiki/George_Russell",
                                "givenName": "George",
                                "familyName": "Russell",
                                "nationality": "British",
                            },
                            "Constructor": {
                                "constructorId": "mercedes",
                                "url": "https://en.wikipedia.org/wiki/Mercedes",
                                "name": "Mercedes",
                                "nationality": "German",
                            },
                            "grid": "1",
                            "laps": "58",
                            "status": "Finished",
                            "Time": {"millis": "4986801", "time": "1:23:06.801"},
                            "FastestLap": {
                                "rank": "6",
                                "lap": "21",
                                "Time": {"time": "1:22.670"},
                            },
                        },
                        {
                            "number": "12",
                            "position": "2",
                            "positionText": "2",
                            "points": "18",
                            "Driver": {
                                "driverId": "antonelli",
                                "permanentNumber": "12",
                                "code": "ANT",
                                "givenName": "Andrea Kimi",
                                "familyName": "Antonelli",
                                "nationality": "Italian",
                            },
                            "Constructor": {
                                "constructorId": "mercedes",
                                "name": "Mercedes",
                            },
                            "grid": "2",
                            "laps": "58",
                            "status": "Finished",
                            "Time": {"millis": "4989000", "time": "+1.234"},
                        },
                    ],
                }
            ],
        }
    }
}

QUALIFYING_2026_R1 = {
    "MRData": {
        "RaceTable": {
            "season": "2026",
            "round": "1",
            "Races": [
                {
                    "season": "2026",
                    "round": "1",
                    "raceName": "Australian Grand Prix",
                    "QualifyingResults": [
                        {
                            "number": "63",
                            "position": "1",
                            "Driver": {
                                "driverId": "russell",
                                "permanentNumber": "63",
                                "code": "RUS",
                                "givenName": "George",
                                "familyName": "Russell",
                                "nationality": "British",
                            },
                            "Constructor": {
                                "constructorId": "mercedes",
                                "name": "Mercedes",
                            },
                            "Q1": "1:19.507",
                            "Q2": "1:18.934",
                            "Q3": "1:18.518",
                        }
                    ],
                }
            ],
        }
    }
}

DRIVERS_2026 = {
    "MRData": {
        "limit": "100",
        "offset": "0",
        "total": "2",
        "DriverTable": {
            "season": "2026",
            "Drivers": [
                {
                    "driverId": "antonelli",
                    "permanentNumber": "12",
                    "code": "ANT",
                    "url": "https://en.wikipedia.org/wiki/Andrea_Kimi_Antonelli",
                    "givenName": "Andrea Kimi",
                    "familyName": "Antonelli",
                    "dateOfBirth": "2006-08-25",
                    "nationality": "Italian",
                },
                {
                    "driverId": "russell",
                    "permanentNumber": "63",
                    "code": "RUS",
                    "url": "https://en.wikipedia.org/wiki/George_Russell",
                    "givenName": "George",
                    "familyName": "Russell",
                    "dateOfBirth": "1998-02-15",
                    "nationality": "British",
                },
            ],
        },
    }
}

DRIVERS_EMPTY_2027 = {
    "MRData": {
        "limit": "100",
        "offset": "0",
        "total": "0",
        "DriverTable": {"season": "2027", "Drivers": []},
    }
}

OPENF1_SESSIONS_2027 = [
    {
        "session_key": 900,
        "session_type": "Race",
        "session_name": "Abu Dhabi Grand Prix Race",
        "date_start": "2026-12-06T13:00:00+00:00",
        "date_end": "2026-12-06T15:00:00+00:00",
        "meeting_key": 1302,
        "circuit_key": 70,
        "circuit_short_name": "Yas Marina Circuit",
        "country_key": 21,
        "country_code": "UAE",
        "country_name": "United Arab Emirates",
        "location": "Yas Marina",
        "gmt_offset": "04:00:00",
        "year": 2026,
        "is_cancelled": False,
    },
    {
        "session_key": 92713091,
        "session_type": "Practice",
        "session_name": "Day 1",
        "date_start": "2027-02-24T04:00:00+00:00",
        "date_end": "2027-02-24T12:00:00+00:00",
        "meeting_key": 1309,
        "circuit_short_name": "Sakhir",
        "country_name": "Bahrain",
        "location": "Sakhir",
        "year": 2027,
        "is_cancelled": False,
    },
    {
        "session_key": 92713100,
        "session_type": "Practice",
        "session_name": "Day 2",
        "date_start": "2027-02-25T04:00:00+00:00",
        "date_end": "2027-02-25T12:00:00+00:00",
        "meeting_key": 1309,
        "circuit_short_name": "Sakhir",
        "country_name": "Bahrain",
        "location": "Sakhir",
        "year": 2027,
        "is_cancelled": False,
    },
]

LIVE_SESSION = {
    "session_key": 11436,
    "session_type": "Race",
    "session_name": "Race",
    "date_start": "2026-12-06T13:00:00+00:00",
    "date_end": "2026-12-06T15:00:00+00:00",
    "meeting_key": 1302,
    "circuit_key": 70,
    "circuit_short_name": "Yas Marina Circuit",
    "country_key": 21,
    "country_code": "UAE",
    "country_name": "United Arab Emirates",
    "location": "Yas Marina",
    "gmt_offset": "04:00:00",
    "year": 2026,
    "is_cancelled": False,
}

LIVE_DRIVERS = [
    {
        "meeting_key": 1302,
        "session_key": 11436,
        "driver_number": 1,
        "broadcast_name": "L NORRIS",
        "full_name": "Lando NORRIS",
        "name_acronym": "NOR",
        "team_name": "McLaren",
        "team_colour": "F47600",
        "first_name": "Lando",
        "last_name": "Norris",
    },
    {
        "meeting_key": 1302,
        "session_key": 11436,
        "driver_number": 63,
        "broadcast_name": "G RUSSELL",
        "full_name": "George RUSSELL",
        "name_acronym": "RUS",
        "team_name": "Mercedes",
        "team_colour": "27F4D2",
        "first_name": "George",
        "last_name": "Russell",
    },
]

LIVE_POSITIONS = [
    {
        "date": "2026-12-06T12:07:37.477000+00:00",
        "session_key": 11436,
        "meeting_key": 1302,
        "position": 1,
        "driver_number": 1,
    },
    {
        "date": "2026-12-06T13:10:00.000000+00:00",
        "session_key": 11436,
        "meeting_key": 1302,
        "position": 2,
        "driver_number": 1,
    },
    {
        "date": "2026-12-06T13:05:00.000000+00:00",
        "session_key": 11436,
        "meeting_key": 1302,
        "position": 1,
        "driver_number": 63,
    },
]

LIVE_LAPS = [
    {
        "meeting_key": 1302,
        "session_key": 11436,
        "driver_number": 1,
        "lap_number": 1,
        "date_start": "2026-12-06T13:03:31.436000+00:00",
        "lap_duration": 96.885,
        "is_pit_out_lap": False,
    },
    {
        "meeting_key": 1302,
        "session_key": 11436,
        "driver_number": 1,
        "lap_number": 2,
        "date_start": "2026-12-06T13:05:10.000000+00:00",
        "lap_duration": 95.123,
        "is_pit_out_lap": False,
    },
    {
        "meeting_key": 1302,
        "session_key": 11436,
        "driver_number": 63,
        "lap_number": 1,
        "date_start": "2026-12-06T13:03:35.000000+00:00",
        "lap_duration": None,
        "is_pit_out_lap": True,
    },
]

LIVE_RACE_CONTROL = [
    {
        "meeting_key": 1302,
        "session_key": 11436,
        "date": f"2026-12-06T12:{14 + index:02d}:41+00:00",
        "driver_number": None,
        "lap_number": index,
        "category": "Flag",
        "flag": "CLEAR",
        "scope": "Sector",
        "sector": 14,
        "qualifying_phase": None,
        "message": f"CLEAR IN TRACK SECTOR {index}",
    }
    for index in range(17)
]

LIVE_WEATHER = [
    {
        "date": "2026-12-06T12:08:08.444000+00:00",
        "session_key": 11436,
        "rainfall": 0,
        "pressure": 1014.1,
        "wind_speed": 0.9,
        "humidity": 64.1,
        "wind_direction": 109,
        "meeting_key": 1302,
        "track_temperature": 32.6,
        "air_temperature": 26.8,
    },
    {
        "date": "2026-12-06T14:08:08.444000+00:00",
        "session_key": 11436,
        "rainfall": 1,
        "pressure": 1012.0,
        "wind_speed": 2.1,
        "humidity": 70.0,
        "wind_direction": 120,
        "meeting_key": 1302,
        "track_temperature": 30.1,
        "air_temperature": 25.2,
    },
]


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {url}")


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        [
            "f1_status",
            "f1_schedule",
            "f1_standings",
            "f1_race",
            "f1_drivers",
            "f1_session",
        ]
    )
    assert len(names) <= 6
    for tool in module.plugin.tools:
        assert tool.toolset == "f1"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: f1-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/f1-desk"
        in text
    )
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "request_timeout_seconds:" in text
    assert "openf1_min_interval_seconds:" in text
    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert {
        "f1",
        "f1 status",
        "f1 schedule",
        "f1 standings",
        "f1 race",
        "f1 drivers",
        "f1 sessions",
        "f1 live",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_reports_sources_without_network(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(
        _services(tmp_path, openf1_min_interval_seconds=0.35)
    )
    assert result["ok"] is True
    assert result["plugin"] == "f1-desk"
    assert result["keyless"] is True
    assert result["current_season"] == 2027
    assert result["current_date"] == "2027-01-02"
    assert result["timeout_seconds"] == 20
    assert result["openf1_min_interval_seconds"] == 0.35
    assert result["sources"]["jolpica_base"] == "https://api.jolpi.ca/ergast/f1/"
    assert result["sources"]["openf1_base"] == "https://api.openf1.org/v1/"
    assert "500 requests/hour" in result["rate_limits"]["jolpica"]
    assert "3 requests/second" in result["rate_limits"]["openf1"]
    assert result["licensing"]["jolpica"]["license"] == "CC BY-NC-SA 4.0"
    assert result["verified"] == "2027-01-02"
    assert len(result["verified_notes"]) >= 5
    assert any("401/403" in item or "paid" in item for item in result["timing_caveats"])


def test_status_settings_are_clamped(tmp_path):
    store = submodule("store")
    high = store.status(_services(tmp_path, request_timeout_seconds=999,
                                  openf1_min_interval_seconds=99))
    assert high["timeout_seconds"] == 120
    assert high["openf1_min_interval_seconds"] == 5.0
    low = store.status(_services(tmp_path, request_timeout_seconds=1,
                                 openf1_min_interval_seconds=-2))
    assert low["timeout_seconds"] == 5
    assert low["openf1_min_interval_seconds"] == 0.0


# ── schedule ──────────────────────────────────────────────────────────────────


def test_schedule_normalizes_and_sorts_races(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("2027/races.json", RACES_2027)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.schedule(_services(tmp_path), season=2027)
    assert result["ok"] is True
    assert result["service"] == "schedule"
    assert result["season"] == 2027
    assert result["count"] == 2
    assert [race["round"] for race in result["races"]] == [1, 2]
    first = result["races"][0]
    assert first == {
        "season": 2027,
        "round": 1,
        "name": "Bahrain Grand Prix",
        "date": "2027-03-14",
        "time": "15:00:00Z",
        "circuit": "Bahrain International Circuit",
        "circuit_id": "bahrain",
        "locality": "Sakhir",
        "country": "Bahrain",
        "url": "https://en.wikipedia.org/wiki/2027_Bahrain_Grand_Prix",
        "has_sprint": True,
        "sprint_date": "2027-03-13",
        "sprint_time": "12:00:00Z",
    }
    second = result["races"][1]
    assert second["has_sprint"] is False
    assert second["sprint_date"] is None
    assert second["round"] == 2
    assert _query(fake.calls[0]["url"]) == {"limit": ["100"]}
    assert fake.calls[0]["url"].startswith(
        "https://api.jolpi.ca/ergast/f1/2027/races.json?"
    )


def test_schedule_defaults_to_current_year_and_handles_empty(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    empty = {
        "MRData": {
            "limit": "100",
            "offset": "0",
            "total": "0",
            "RaceTable": {"season": "2028", "Races": []},
        }
    }
    fake = FakeFetcher(
        [("2027/races.json", RACES_2027), ("2028/races.json", empty)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.schedule(_services(tmp_path))
    assert result["season"] == 2027
    assert result["count"] == 2
    assert "/2027/races.json" in fake.calls[0]["url"]

    monkeypatch.setattr(store, "_utc_now", lambda: datetime(2028, 1, 2, tzinfo=timezone.utc))
    result = store.schedule(_services(tmp_path))
    assert result["season"] == 2028
    assert result["count"] == 0
    assert "No races are listed for 2028" in result["note"]


def test_schedule_rejects_invalid_season(tmp_path):
    store = submodule("store")
    services = _services(tmp_path)
    for bad in (1949, 2101, 0, True, 2027.5, "soon"):
        with pytest.raises(store.F1Error) as info:
            store.schedule(services, season=bad)
        assert info.value.reason == "invalid_season", bad


# ── standings ─────────────────────────────────────────────────────────────────


def test_standings_drivers_normalized(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("2026/driverStandings.json", STANDINGS_DRIVERS_2026)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(_services(tmp_path), season=2026, kind="drivers")
    assert result["ok"] is True
    assert result["kind"] == "drivers"
    assert result["season"] == 2026
    assert result["round"] == 23
    assert result["count"] == 2
    first, second = result["standings"]
    assert first == {
        "position": 1,
        "name": "Andrea Kimi Antonelli",
        "code": "ANT",
        "number": 12,
        "nationality": "Italian",
        "team": "Mercedes",
        "constructors": ["Mercedes"],
        "points": 442,
        "wins": 10,
        "driver_id": "antonelli",
    }
    assert second["points"] == 419.5
    assert second["team"] == "Aprilia"
    assert _query(fake.calls[0]["url"]) == {"limit": ["100"]}


def test_standings_constructors_normalized(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("2026/constructorStandings.json", STANDINGS_CONSTRUCTORS_2026)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(_services(tmp_path), season=2026, kind="constructors")
    assert result["kind"] == "constructors"
    assert result["count"] == 1
    assert result["standings"][0] == {
        "position": 1,
        "name": "Mercedes",
        "nationality": "German",
        "points": 736,
        "wins": 13,
        "constructor_id": "mercedes",
    }


def test_standings_empty_offseason_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("2027/driverStandings.json", STANDINGS_EMPTY_2027)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(_services(tmp_path), season=2027)
    assert result["count"] == 0
    assert result["standings"] == []
    assert result["round"] is None
    assert "No drivers standings are published for 2027 yet" in result["note"]

    with pytest.raises(store.F1Error) as info:
        store.standings(_services(tmp_path), season=2027, kind="teams")
    assert info.value.reason == "invalid_kind"
    with pytest.raises(store.F1Error) as info:
        store.standings(_services(tmp_path), season=1800)
    assert info.value.reason == "invalid_season"


# ── race ──────────────────────────────────────────────────────────────────────


def test_race_results_and_qualifying_normalized(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("2026/1/results.json", RESULTS_2026_R1),
            ("2026/1/qualifying.json", QUALIFYING_2026_R1),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.race(_services(tmp_path), season=2026, round_no=1)
    assert result["ok"] is True
    assert result["season"] == 2026
    assert result["round"] == 1
    assert result["race"]["name"] == "Australian Grand Prix"
    assert result["race"]["circuit"] == "Albert Park Circuit"
    assert result["count"] == 2
    winner = result["results"][0]
    assert winner["position"] == 1
    assert winner["driver"] == "George Russell"
    assert winner["code"] == "RUS"
    assert winner["number"] == 63
    assert winner["team"] == "Mercedes"
    assert winner["laps"] == 58
    assert winner["grid"] == 1
    assert winner["time"] == "1:23:06.801"
    assert winner["status"] == "Finished"
    assert winner["points"] == 25
    assert winner["fastest_lap"] == "1:22.670"
    assert result["qualifying_count"] == 1
    quali = result["qualifying"][0]
    assert quali["driver"] == "George Russell"
    assert quali["q1"] == "1:19.507"
    assert quali["q2"] == "1:18.934"
    assert quali["q3"] == "1:18.518"
    assert _query(fake.calls[0]["url"]) == {"limit": ["100"]}
    assert len(fake.calls) == 2


def test_race_empty_round_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    empty = {
        "MRData": {
            "limit": "100",
            "offset": "0",
            "total": "0",
            "RaceTable": {"season": "2027", "round": "1", "Races": []},
        }
    }
    fake = FakeFetcher([("2027/1/results.json", empty)])
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.F1Error) as info:
        store.race(_services(tmp_path), season=2027, round_no=1)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "No results are published yet for 2027 round 1" in str(info.value)
    assert len(fake.calls) == 1
    for bad in (0, 31, True, 1.5, "x"):
        with pytest.raises(store.F1Error) as info:
            store.race(_services(tmp_path), season=2026, round_no=bad)
        assert info.value.reason == "invalid_round", bad


def test_race_keeps_results_when_qualifying_fails(tmp_path, monkeypatch):
    store = submodule("store")
    degraded = store.F1Error("Qualifying request failed (HTTP 503)", reason="http_error", status=503)
    fake = FakeFetcher(
        [
            ("2026/1/results.json", RESULTS_2026_R1),
            ("2026/1/qualifying.json", degraded),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.race(_services(tmp_path), season=2026, round_no=1)
    assert result["count"] == 2
    assert result["qualifying"] == []
    assert "Qualifying unavailable" in result["qualifying_note"]
    assert "503" in result["qualifying_note"]


# ── drivers ───────────────────────────────────────────────────────────────────


def test_drivers_enriched_with_team_from_standings(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("2026/drivers.json", DRIVERS_2026),
            ("2026/driverStandings.json", STANDINGS_DRIVERS_2026),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.drivers(_services(tmp_path), season=2026)
    assert result["ok"] is True
    assert result["season"] == 2026
    assert result["count"] == 2
    assert result["total"] == 2
    assert result["truncated"] is False
    by_id = {row["driver_id"]: row for row in result["drivers"]}
    assert by_id["antonelli"]["team"] == "Mercedes"
    assert by_id["antonelli"]["name"] == "Andrea Kimi Antonelli"
    assert by_id["antonelli"]["number"] == 12
    assert by_id["russell"]["team"] is None
    assert _query(fake.calls[0]["url"]) == {"limit": ["100"]}


def test_drivers_offseason_empty_and_standings_failure(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher([("2027/drivers.json", DRIVERS_EMPTY_2027)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.drivers(_services(tmp_path), season=2027)
    assert result["count"] == 0
    assert result["drivers"] == []
    assert "No drivers are listed for 2027 yet" in result["note"]
    # No standings lookup is attempted for an empty driver list.
    assert len(fake.calls) == 1

    degraded = store.F1Error("standings down", reason="http_error", status=503)
    fake2 = FakeFetcher(
        [
            ("2026/drivers.json", DRIVERS_2026),
            ("2026/driverStandings.json", degraded),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake2)
    result = store.drivers(_services(tmp_path), season=2026)
    assert result["count"] == 2
    assert all(row["team"] is None for row in result["drivers"])


# ── OpenF1 sessions list ──────────────────────────────────────────────────────


def test_sessions_selects_upcoming_and_caps(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher([("/v1/sessions?year=2027", OPENF1_SESSIONS_2027)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.sessions(_services(tmp_path), year=2027, limit=1)
    assert result["selection"] == "upcoming"
    assert result["total"] == 3
    assert result["count"] == 1
    assert result["sessions"][0]["session_key"] == 92713091
    assert result["sessions"][0]["circuit_short_name"] == "Sakhir"
    assert _query(fake.calls[0]["url"]) == {"year": ["2027"]}

    both = store.sessions(_services(tmp_path), year=2027, limit=5)
    assert both["count"] == 2
    assert [row["session_key"] for row in both["sessions"]] == [92713091, 92713100]


def test_sessions_recent_when_all_past_and_meeting_filter(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher([("/v1/sessions?year=2026", [OPENF1_SESSIONS_2027[0]])])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.sessions(_services(tmp_path), year=2026, limit=5)
    assert result["selection"] == "recent"
    assert [row["session_key"] for row in result["sessions"]] == [900]

    fake2 = FakeFetcher([("/v1/sessions?meeting_key=1309", OPENF1_SESSIONS_2027[1:])])
    monkeypatch.setattr(store, "fetch_json", fake2)
    result = store.sessions(_services(tmp_path), meeting_key=1309, limit=1)
    assert result["selection"] == "meeting"
    assert result["meeting_key"] == 1309
    assert result["year"] is None
    assert result["total"] == 2
    assert result["count"] == 1
    assert result["sessions"][0]["session_key"] == 92713091
    assert _query(fake2.calls[0]["url"]) == {"meeting_key": ["1309"]}


def test_sessions_defaults_year_and_validates(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    empty = []
    fake = FakeFetcher([("/v1/sessions?year=2027", empty)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.sessions(_services(tmp_path))
    assert result["year"] == 2027
    assert result["count"] == 0
    assert "No OpenF1 sessions are listed for 2027" in result["note"]
    for bad in (2022, 1800, 2101, True, 2027.5, "future"):
        with pytest.raises(store.F1Error) as info:
            store.sessions(_services(tmp_path), year=bad)
        assert info.value.reason == "invalid_year", bad
    for bad in (0, 21, -1, True, 1.5, "many"):
        with pytest.raises(store.F1Error) as info:
            store.sessions(_services(tmp_path), year=2027, limit=bad)
        assert info.value.reason == "invalid_limit", bad
    with pytest.raises(store.F1Error) as info:
        store.sessions(_services(tmp_path), year=2027, meeting_key=0)
    assert info.value.reason == "invalid_meeting_key"


# ── OpenF1 session data ───────────────────────────────────────────────────────


def _live_routes(session_key_fragment="/v1/sessions?session_key=11436"):
    return [
        (session_key_fragment, [LIVE_SESSION]),
        ("/v1/drivers?session_key=11436", LIVE_DRIVERS),
        ("/v1/position?session_key=11436", LIVE_POSITIONS),
        ("/v1/laps?session_key=11436", LIVE_LAPS),
        ("/v1/race_control?session_key=11436", LIVE_RACE_CONTROL),
        ("/v1/weather?session_key=11436", LIVE_WEATHER),
    ]


def test_session_data_merges_positions_laps_and_caps(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(_live_routes())
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.session_data(_services(tmp_path), session_key=11436)
    assert result["ok"] is True
    assert result["service"] == "live"
    assert result["source"] == "openf1"
    assert result["session_key"] == 11436
    assert result["requested_session_key"] == 11436
    assert result["is_live"] is False
    assert result["is_upcoming"] is False
    assert result["count"] == 2
    by_number = {row["driver_number"]: row for row in result["drivers"]}
    assert by_number[1]["position"] == 2  # latest of two position rows wins
    assert by_number[63]["position"] == 1
    assert by_number[1]["last_lap"]["lap_number"] == 2
    assert by_number[1]["last_lap"]["lap_duration"] == 95.123
    assert by_number[63]["last_lap"]["lap_number"] == 1
    assert by_number[63]["last_lap"]["is_pit_out_lap"] is True
    assert [row["position"] for row in result["positions"]] == [1, 2]
    assert [row["driver_number"] for row in result["positions"]] == [63, 1]
    assert [row["driver_number"] for row in result["last_laps"]] == [63, 1]
    assert result["race_control_total"] == 17
    assert len(result["race_control"]) == 15
    assert result["race_control"][0]["message"] == "CLEAR IN TRACK SECTOR 2"
    assert result["race_control"][-1]["message"] == "CLEAR IN TRACK SECTOR 16"
    assert result["weather"]["date"] == "2026-12-06T14:08:08.444000+00:00"
    assert result["weather"]["air_temperature"] == 25.2
    assert result["weather"]["rainfall"] == 1
    assert any("not live right now" in note for note in result["notes"])
    assert len(fake.calls) == 6


def test_session_data_latest_and_live_flag(tmp_path, monkeypatch):
    store = submodule("store")
    live_now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "_utc_now", lambda: live_now)
    routes = [
        ("/v1/sessions?session_key=latest", [LIVE_SESSION]),
        ("/v1/drivers?session_key=11436", LIVE_DRIVERS),
        ("/v1/position?session_key=11436", LIVE_POSITIONS),
        ("/v1/laps?session_key=11436", LIVE_LAPS),
        ("/v1/race_control?session_key=11436", LIVE_RACE_CONTROL),
        ("/v1/weather?session_key=11436", LIVE_WEATHER),
    ]
    fake = FakeFetcher(routes)
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.session_data(_services(tmp_path))
    assert result["requested_session_key"] == "latest"
    assert result["session_key"] == 11436
    assert result["is_live"] is True
    assert result["is_upcoming"] is False
    assert not any("not live right now" in note for note in result["notes"])
    assert fake.calls[0]["url"].endswith("/v1/sessions?session_key=latest")


def test_session_data_meeting_key_picks_live_then_latest(tmp_path, monkeypatch):
    store = submodule("store")
    live_now = datetime(2027, 2, 24, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "_utc_now", lambda: live_now)
    routes = [
        ("/v1/sessions?meeting_key=1309", OPENF1_SESSIONS_2027[1:]),
        ("/v1/drivers?session_key=92713091", LIVE_DRIVERS),
        ("/v1/position?session_key=92713091", LIVE_POSITIONS),
        ("/v1/laps?session_key=92713091", LIVE_LAPS),
        ("/v1/race_control?session_key=92713091", LIVE_RACE_CONTROL),
        ("/v1/weather?session_key=92713091", LIVE_WEATHER),
        ("/v1/drivers?session_key=92713100", LIVE_DRIVERS),
        ("/v1/position?session_key=92713100", LIVE_POSITIONS),
        ("/v1/laps?session_key=92713100", LIVE_LAPS),
        ("/v1/race_control?session_key=92713100", LIVE_RACE_CONTROL),
        ("/v1/weather?session_key=92713100", LIVE_WEATHER),
    ]
    fake = FakeFetcher(routes)
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.session_data(_services(tmp_path), meeting_key=1309)
    assert result["requested_session_key"] == "meeting:1309"
    assert result["session_key"] == 92713091
    assert result["is_live"] is True
    # First call is the meeting lookup, then five session endpoints.
    assert len(fake.calls) == 6
    assert fake.calls[0]["url"].endswith("/v1/sessions?meeting_key=1309")

    # Outside the session window the latest session of the meeting is chosen.
    later = datetime(2027, 3, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "_utc_now", lambda: later)
    fake2 = FakeFetcher(routes)
    monkeypatch.setattr(store, "fetch_json", fake2)
    result2 = store.session_data(_services(tmp_path), meeting_key=1309)
    assert result2["session_key"] == 92713100
    assert result2["is_live"] is False
    assert result2["is_upcoming"] is False


def test_session_data_errors_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/v1/sessions?session_key=999", [])])
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.F1Error) as info:
        store.session_data(_services(tmp_path), session_key=999)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert len(fake.calls) == 1

    for bad in (0, -3, True, 1.5, "soon", ""):
        if bad == "":
            continue  # empty string behaves like omitted (latest)
        with pytest.raises(store.F1Error) as info:
            store.session_data(_services(tmp_path), session_key=bad)
        assert info.value.reason == "invalid_session_key", bad
    for bad in (0, -1, True, 1.5, "today"):
        with pytest.raises(store.F1Error) as info:
            store.session_data(_services(tmp_path), meeting_key=bad)
        assert info.value.reason == "invalid_meeting_key", bad


# ── fetch_json ────────────────────────────────────────────────────────────────


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self, size=None):
        if size is None:
            return self._raw
        return self._raw[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.mark.parametrize(
    "url",
    [
        "http://api.jolpi.ca/ergast/f1/2027/races.json",
        "https://evil.example.com/ergast/f1/2027/races.json",
        "https://user:pass@api.jolpi.ca/ergast/f1/2027/races.json",
        "https://api.jolpi.ca.evil.com/ergast/f1/2027/races.json",
        "ftp://api.jolpi.ca/ergast/f1/2027/races.json",
        "",
        None,
    ],
)
def test_fetch_json_rejects_unsafe_urls(url):
    store = submodule("store")
    with pytest.raises(store.F1Error) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_url"


def test_fetch_json_sets_user_agents_and_parses(monkeypatch):
    store = submodule("store")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append((request.full_url, dict(request.header_items()), timeout))
        return FakeResponse({"MRData": {"total": "1"}})

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    data = store.fetch_json("https://api.jolpi.ca/ergast/f1/2027/races.json", timeout=12)
    assert data == {"MRData": {"total": "1"}}
    url, headers, timeout = seen[0]
    assert url == "https://api.jolpi.ca/ergast/f1/2027/races.json"
    assert headers["User-agent"] == "EvaF1Desk/0.1 (contact@example.invalid)"
    assert headers["Accept"] == "application/json"
    assert timeout == 12.0

    store.fetch_json("https://api.openf1.org/v1/sessions?year=2027")
    assert seen[1][1]["User-agent"] == "EvaF1Desk/0.1 (contact@example.invalid)"
    assert seen[1][0].startswith("https://api.openf1.org/")


def test_fetch_json_maps_http_network_size_and_json_errors(monkeypatch):
    store = submodule("store")
    url = "https://api.jolpi.ca/ergast/f1/2027/races.json"

    def raising(exc):
        def fake_urlopen(request, timeout=None):
            raise exc
        return fake_urlopen

    cases = [
        (
            urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b'{"message":"no such thing"}')),
            "not_found",
            404,
            "no such thing",
        ),
        (
            urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b"slow down")),
            "rate_limited",
            429,
            "slow down",
        ),
        (
            urllib.error.HTTPError(url, 503, "Unavailable", {}, io.BytesIO(b"")),
            "http_error",
            503,
            "HTTP 503",
        ),
    ]
    for exc, reason, status, fragment in cases:
        monkeypatch.setattr(store.urllib.request, "urlopen", raising(exc))
        with pytest.raises(store.F1Error) as info:
            store.fetch_json(url)
        assert info.value.reason == reason
        assert info.value.status == status
        assert fragment in str(info.value)

    openf1 = "https://api.openf1.org/v1/position?session_key=1"
    for status, fragment in ((401, "paid OpenF1 subscription"), (403, "paid OpenF1 subscription")):
        exc = urllib.error.HTTPError(
            openf1, status, "Forbidden", {}, io.BytesIO(b'{"details":"live only"}')
        )
        monkeypatch.setattr(store.urllib.request, "urlopen", raising(exc))
        with pytest.raises(store.F1Error) as info:
            store.fetch_json(openf1)
        assert info.value.reason == "live_restricted"
        assert info.value.status == status
        assert fragment in str(info.value)

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        raising(urllib.error.URLError("dns failure")),
    )
    with pytest.raises(store.F1Error) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request, "urlopen", raising(TimeoutError("timed out"))
    )
    with pytest.raises(store.F1Error) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store.F1Error) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(
        store.urllib.request, "urlopen", lambda request, timeout=None: FakeResponse(b"not json")
    )
    with pytest.raises(store.F1Error) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


def test_fetch_json_rejects_malformed_envelopes(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("2027/races.json", {"unexpected": True})])
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.F1Error) as info:
        store.schedule(_services(tmp_path), season=2027)
    assert info.value.reason == "invalid_response"


# ── handlers and TestHost ─────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_schedule(services, tools.ScheduleParams(season=2027)),
        tools.handle_standings(services, tools.StandingsParams(season=2027)),
        tools.handle_race(services, tools.RaceParams(season=2027, round=1)),
        tools.handle_drivers(services, tools.DriversParams(season=2027)),
        tools.handle_session(services, tools.SessionParams(year=2027)),
        tools.handle_session(services, tools.SessionParams(session_key=11436)),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    bad = tools.handle_race(services, tools.RaceParams(season=2027, round=99))
    assert isinstance(bad, ToolError)
    assert bad.details["reason"] == "invalid_round"

    live_restricted = store.F1Error(
        "OpenF1 live data needs a paid subscription", reason="live_restricted", status=403
    )
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: (_ for _ in ()).throw(live_restricted))
    limited = tools.handle_session(services, tools.SessionParams(session_key="latest"))
    assert isinstance(limited, ToolError)
    assert limited.details["reason"] == "live_restricted"
    assert limited.details["status"] == 403

    status_result = tools.handle_status(_services(tmp_path, request_timeout_seconds="oops"))
    assert status_result["ok"] is True


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [
            ("2027/races.json", RACES_2027),
            ("2027/driverStandings.json", STANDINGS_EMPTY_2027),
            (
                "2027/1/results.json",
                {
                    "MRData": {
                        "limit": "100",
                        "offset": "0",
                        "total": "0",
                        "RaceTable": {"season": "2027", "round": "1", "Races": []},
                    }
                },
            ),
            ("2026/1/results.json", RESULTS_2026_R1),
            ("2026/1/qualifying.json", QUALIFYING_2026_R1),
            ("2026/drivers.json", DRIVERS_2026),
            ("2026/driverStandings.json", STANDINGS_DRIVERS_2026),
            ("/v1/sessions?year=2027", OPENF1_SESSIONS_2027),
            ("/v1/sessions?session_key=11436", [LIVE_SESSION]),
            ("/v1/drivers?session_key=11436", LIVE_DRIVERS),
            ("/v1/position?session_key=11436", LIVE_POSITIONS),
            ("/v1/laps?session_key=11436", LIVE_LAPS),
            ("/v1/race_control?session_key=11436", LIVE_RACE_CONTROL),
            ("/v1/weather?session_key=11436", LIVE_WEATHER),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(
        profile_home=tmp_path, settings={"openf1_min_interval_seconds": 0}
    )
    with TestHost(module.plugin, services=services, plugin_id="f1-desk") as host:
        status = host.call_tool("f1_status", {})
        assert status["current_season"] == 2027
        sched = host.call_tool("f1_schedule", {"season": 2027})
        assert sched["count"] == 2
        standings = host.call_tool(
            "f1_standings", {"season": 2027, "kind": "drivers"}
        )
        assert standings["count"] == 0
        race = host.call_tool("f1_race", {"season": 2026, "round": 1})
        assert race["results"][0]["driver"] == "George Russell"
        assert race["qualifying_count"] == 1
        drivers = host.call_tool("f1_drivers", {"season": 2026})
        assert drivers["count"] == 2
        sessions = host.call_tool("f1_session", {"year": 2027, "limit": 1})
        assert sessions["sessions"][0]["session_key"] == 92713091
        live = host.call_tool("f1_session", {"session_key": 11436})
        assert live["session_key"] == 11436
        assert live["weather"]["air_temperature"] == 25.2

        missing = host.call_tool("f1_race", {"season": 2027, "round": 1})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"
        with pytest.raises(ArgumentError):
            host.call_tool("f1_schedule", {"season": "next"})
        with pytest.raises(ArgumentError):
            host.call_tool("f1_session", {"bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("f1_race", {})
