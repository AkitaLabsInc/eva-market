"""WRC Desk: manifest, calendar, standings, rally classification, CLI and errors (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
from datetime import UTC, date, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from wrc_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()
TODAY = date(2027, 1, 2)


def _round(order, event_id, name, start, end, country, location, slug=None, season_id=47):
    return {
        "seasonId": season_id,
        "eventId": event_id,
        "order": order,
        "event": {
            "eventId": event_id,
            "name": name,
            "slug": slug or "",
            "startDate": start,
            "finishDate": end,
            "country": {"countryId": 1, "name": country, "iso2": "XX", "iso3": "XXX"},
            "location": location,
        },
    }


SEASONS = [
    {"seasonId": 1, "name": "World Rally Championship", "year": 2018},
    {"seasonId": 4, "name": "World Rally Championship", "year": 2019},
    {"seasonId": 6, "name": "World Rally Championship", "year": 2020},
    {"seasonId": 8, "name": "World Rally Championship", "year": 2021},
    {"seasonId": 11, "name": "World Rally Championship", "year": 2022},
    {"seasonId": 12, "name": "European Rally Championship", "year": 2022},
    {"seasonId": 20, "name": "World Rally Championship", "year": 2023},
    {"seasonId": 28, "name": "World Rally Championship", "year": 2024},
    {"seasonId": 34, "name": "World Rally Championship", "year": 2025},
    {"seasonId": 35, "name": "European Rally Championship", "year": 2025},
    {"seasonId": 47, "name": "World Rally Championship", "year": 2026},
    {"seasonId": 48, "name": "European Rally Championship", "year": 2026},
    {"seasonId": 50, "name": "World Rally Championship", "year": 2027},
    {"seasonId": 54, "name": "European Rally Championship", "year": 2027},
]

EMPTY_SEASON_IDS = {1: 2018, 4: 2019, 6: 2020, 8: 2021, 11: 2022, 20: 2023, 28: 2024, 34: 2025}

SEASON_2026 = {
    "seasonId": 47,
    "name": "World Rally Championship",
    "year": 2026,
    "seasonRounds": [
        _round(1, 635, "Rallye Monte Carlo", "2026-01-22", "2026-01-25", "Monaco", "Gap, Provence-Alpes-Côte d'Azur", "26-wrc-monte"),
        _round(13, 647, "Rally Italia Sardegna", "2026-10-01", "2026-10-04", "Italy", "Olbia", "26-wrc-sardegna"),
    ],
    "championships": [
        {"championshipId": 333, "seasonId": 47, "name": "FIA World Rally Championship for Drivers", "type": "Drivers"},
        {"championshipId": 334, "seasonId": 47, "name": "FIA World Rally Championship for Co-Drivers", "type": "Codrivers"},
        {"championshipId": 335, "seasonId": 47, "name": "FIA World Rally Championship for Manufacturers", "type": "Manufacturer"},
        {"championshipId": 336, "seasonId": 47, "name": "FIA World Rally Championship for Teams", "type": "Manufacturer"},
    ],
}

SEASON_2027 = {
    "seasonId": 50,
    "name": "World Rally Championship",
    "year": 2027,
    "seasonRounds": [
        _round(1, 698, "Rallye Monte-Carlo", "2027-01-21", "2027-01-24", "Monaco", "Monaco", "2027-wrc-monte", 50),
        _round(2, 699, "Rally Sweden", "2027-02-18", "2027-02-21", "Sweden", "Umeå", "2027-wrc-sweden", 50),
        _round(15, 712, "Rally Saudi Arabia", "2027-11-25", "2027-11-28", "Saudi Arabia", "Jeddah", "2027-wrc-saudi", 50),
    ],
    "championships": [
        {"championshipId": 374, "seasonId": 50, "name": "FIA WRC1 World Championship for Drivers", "type": "Drivers"},
        {"championshipId": 375, "seasonId": 50, "name": "FIA WRC1 World Championship for Co-Drivers", "type": "Codrivers"},
        {"championshipId": 376, "seasonId": 50, "name": "FIA World Rally Championship for Constructors", "type": "Manufacturer"},
        {"championshipId": 388, "seasonId": 50, "name": "FIA World Rally Championship for Teams", "type": "Manufacturer"},
    ],
}

CHAMP_DETAIL_333 = {
    "championshipId": 333,
    "seasonId": 47,
    "name": "FIA World Rally Championship for Drivers",
    "type": "Drivers",
    "championshipEntries": [
        {"championshipEntryId": 8203, "fieldOne": "Elfyn", "fieldTwo": "EVANS", "fieldThree": "GBR", "fieldFour": "Toyota", "fieldFive": "TOYOTA GAZOO RACING WRT"},
        {"championshipEntryId": 8202, "fieldOne": "Oliver", "fieldTwo": "SOLBERG", "fieldThree": "SWE", "fieldFour": "Toyota", "fieldFive": "TOYOTA GAZOO RACING WRT"},
        {"championshipEntryId": 8201, "fieldOne": "Sami", "fieldTwo": "PAJARI", "fieldThree": "FIN", "fieldFour": "Toyota", "fieldFive": "TOYOTA GAZOO RACING WRT2"},
    ],
}

CHAMP_OVERALL_333 = {
    "championshipId": 333,
    "entryResults": [
        {"championshipEntryId": 8202, "overallPosition": 2, "overallPoints": 238, "roundResults": []},
        {"championshipEntryId": 8203, "overallPosition": 1, "overallPoints": 243, "roundResults": []},
        {"championshipEntryId": 8201, "overallPosition": 3, "overallPoints": 237, "roundResults": []},
    ],
}

CHAMP_DETAIL_334 = {
    "championshipId": 334,
    "seasonId": 47,
    "name": "FIA World Rally Championship for Co-Drivers",
    "type": "Codrivers",
    "championshipEntries": [
        {"championshipEntryId": 8216, "fieldOne": "Elliott", "fieldTwo": "EDMONDSON", "fieldThree": "GBR", "fieldFour": "Toyota", "fieldFive": "None"},
        {"championshipEntryId": 8217, "fieldOne": "Vincent", "fieldTwo": "LANDAIS", "fieldThree": "FRA", "fieldFour": "Toyota", "fieldFive": "None"},
    ],
}

CHAMP_OVERALL_334 = {
    "championshipId": 334,
    "entryResults": [
        {"championshipEntryId": 8216, "overallPosition": 1, "overallPoints": 243, "roundResults": []},
        {"championshipEntryId": 8217, "overallPosition": 2, "overallPoints": 238, "roundResults": []},
    ],
}

CHAMP_DETAIL_335 = {
    "championshipId": 335,
    "seasonId": 47,
    "name": "FIA World Rally Championship for Manufacturers",
    "type": "Manufacturer",
    "championshipEntries": [
        {"championshipEntryId": 8198, "fieldOne": "TOYOTA GAZOO RACING WRT", "fieldTwo": "Toyota"},
        {"championshipEntryId": 8199, "fieldOne": "HYUNDAI SHELL MOBIS WORLD RALLY TEAM", "fieldTwo": "Hyundai"},
    ],
}

CHAMP_OVERALL_335 = {
    "championshipId": 335,
    "entryResults": [
        {"championshipEntryId": 8198, "overallPosition": 1, "overallPoints": 662, "roundResults": []},
        {"championshipEntryId": 8199, "overallPosition": 2, "overallPoints": 440, "roundResults": []},
    ],
}

CHAMP_DETAIL_374 = {
    "championshipId": 374,
    "seasonId": 50,
    "name": "FIA WRC1 World Championship for Drivers",
    "type": "Drivers",
    "championshipEntries": [],
}
CHAMP_OVERALL_374 = {"championshipId": 374, "entryResults": []}

EVENT_635 = {
    "eventId": 635,
    "name": "Rallye Monte Carlo",
    "country": {"countryId": 147, "name": "Monaco", "iso2": "MC", "iso3": "MCO"},
    "location": "Gap, Provence-Alpes-Côte d'Azur",
    "startDate": "2026-01-22",
    "finishDate": "2026-01-25",
    "rallies": [{"rallyId": 703, "eventId": 635, "itineraryId": 1359, "name": "Rally", "isMain": True}],
}

ENTRIES_703 = [
    {
        "entryId": 59991,
        "driver": {"fullName": "Oliver SOLBERG"},
        "codriver": {"fullName": "Elliott EDMONDSON"},
        "manufacturer": {"name": "Toyota"},
        "entrant": {"name": "TOYOTA GAZOO RACING WRT"},
        "group": {"name": "Rally1"},
        "vehicleModel": "GR Yaris Rally1",
        "identifier": "1",
        "status": "Entry",
    },
    {
        "entryId": 59986,
        "driver": {"fullName": "Elfyn EVANS"},
        "codriver": {"fullName": "Scott MARTIN"},
        "manufacturer": {"name": "Toyota"},
        "entrant": {"name": "TOYOTA GAZOO RACING WRT"},
        "group": {"name": "Rally1"},
        "vehicleModel": "GR Yaris Rally1",
    },
    {
        "entryId": 59985,
        "driver": {"fullName": "Sébastien OGIER"},
        "codriver": {"fullName": "Vincent LANDAIS"},
        "manufacturer": {"name": "Toyota"},
        "entrant": {"name": "TOYOTA GAZOO RACING WRT"},
        "group": {"name": "Rally1"},
        "vehicleModel": "GR Yaris Rally1",
    },
    {
        "entryId": 60049,
        "driver": {"firstName": "Local", "lastName": "HERO"},
        "codriver": None,
        "manufacturer": {"name": "Ford"},
        "entrant": {"name": "M-SPORT FORD WORLD RALLY TEAM"},
        "group": {"name": "Rally2"},
        "vehicleModel": "Fiesta Rally2",
    },
]

RESULTS_703 = [
    {"entryId": 59986, "position": 2, "stageTimeMs": 15950800, "totalTimeMs": 15950800, "totalTime": "PT4H25M50.8S", "diffFirstMs": 51800, "diffFirst": "PT51.8S", "penaltyTimeMs": 0},
    {"entryId": 59991, "position": 1, "stageTimeMs": 15899000, "totalTimeMs": 15899000, "totalTime": "PT4H24M59S", "diffFirstMs": 0, "diffFirst": "PT0S", "penaltyTimeMs": 0},
    {"entryId": 59985, "position": 3, "stageTimeMs": 16021200, "totalTimeMs": 16021200, "totalTime": "PT4H27M1.2S", "diffFirstMs": 122200, "diffFirst": "PT2M2.2S", "penaltyTimeMs": 0},
    {"entryId": 60049, "position": 48, "stageTimeMs": 27156400, "totalTimeMs": 27156400, "totalTime": "PT7H32M36.4S", "diffFirstMs": 11257400, "diffFirst": "PT3H7M37.4S", "penaltyTimeMs": 0},
    "junk",
]

EVENT_647 = {
    "eventId": 647,
    "name": "Rally Italia Sardegna",
    "country": {"countryId": 100, "name": "Italy", "iso2": "IT", "iso3": "ITA"},
    "location": "Olbia",
    "startDate": "2026-10-01",
    "finishDate": "2026-10-04",
    "rallies": [{"rallyId": 715, "eventId": 647, "itineraryId": 1495, "name": "Rally", "isMain": True}],
}

EVENT_698 = {
    "eventId": 698,
    "name": "Rallye Monte-Carlo",
    "country": {"countryId": 147, "name": "Monaco", "iso2": "MC", "iso3": "MCO"},
    "location": "Monaco",
    "startDate": "2027-01-21",
    "finishDate": "2027-01-24",
    "rallies": [{"rallyId": 781, "eventId": 698, "itineraryId": 1501, "name": "Rally", "isMain": True}],
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _routes():
    routes = {
        "/seasons.json": SEASONS,
        "season-detail.json?seasonId=47": SEASON_2026,
        "season-detail.json?seasonId=50": SEASON_2027,
        "championship-detail.json?championshipId=333&seasonId=47": CHAMP_DETAIL_333,
        "championship-overall-results.json?championshipId=333&seasonId=47": CHAMP_OVERALL_333,
        "championship-detail.json?championshipId=334&seasonId=47": CHAMP_DETAIL_334,
        "championship-overall-results.json?championshipId=334&seasonId=47": CHAMP_OVERALL_334,
        "championship-detail.json?championshipId=335&seasonId=47": CHAMP_DETAIL_335,
        "championship-overall-results.json?championshipId=335&seasonId=47": CHAMP_OVERALL_335,
        "championship-detail.json?championshipId=374&seasonId=50": CHAMP_DETAIL_374,
        "championship-overall-results.json?championshipId=374&seasonId=50": CHAMP_OVERALL_374,
        "events/635.json": EVENT_635,
        "events/635/rallies/703/entries.json": ENTRIES_703,
        "events/635/rallies/703/results.json": RESULTS_703,
        "events/647.json": EVENT_647,
        "events/647/rallies/715/entries.json": [],
        "events/647/rallies/715/results.json": "HTTP404",
        "events/698.json": EVENT_698,
        "events/698/rallies/781/entries.json": [],
        "events/698/rallies/781/results.json": [],
    }
    for season_id, year in EMPTY_SEASON_IDS.items():
        routes[f"season-detail.json?seasonId={season_id}"] = {
            "seasonId": season_id,
            "name": "World Rally Championship",
            "year": year,
            "seasonRounds": [],
            "championships": [],
        }
    return routes


def _missing(store_mod, status=404):
    return store_mod.WrcError(f"WRC: HTTP {status}.", reason="http", status=status)


def _fetcher(store_mod, routes=None):
    routes = _routes() if routes is None else routes
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if value == "HTTP404":
                    raise _missing(store_mod, 404)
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
    return store_mod.WrcStore(_services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW), calls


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
    assert names == ["wrc_rally", "wrc_schedule", "wrc_standings", "wrc_status"]
    assert all(tool.toolset == "wrc-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: wrc-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert "requires_hermes: \">=1.1.0\"" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api" in text
    assert "api.wrc.com" in text
    assert (ROOT / "README.md").is_file()
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()
    cli_names = sorted(
        item.name for item in module.plugin.extensions if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["wrc", "wrc rally", "wrc schedule", "wrc standings", "wrc status"]


def test_status_no_network(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=9)

    def fetch(url, headers):
        raise AssertionError("status must not fetch")

    store = store_mod.WrcStore(services, fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "wrc-desk"
    assert status["version"] == "0.1.0"
    assert status["checked_at"] == "2027-01-02T16:00:00Z"
    assert status["source"] == "WRC Live Integration results API (p-p.redbull.com widget API)"
    assert status["verified"] is True
    assert status["verified_at"] == "2027-01-02"
    assert status["base_url"] == "https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api"
    coverage = status["coverage"]
    assert coverage["wrc_seasons_verified"] == "2018-2027"
    assert coverage["latest_verified_season"] == 2027
    assert coverage["latest_verified_season_id"] == 50
    assert coverage["latest_verified_rounds"] == 15
    assert coverage["current_year"] == 2027
    assert status["kinds"] == ["drivers", "co-drivers", "manufacturers"]
    assert status["limits"]["standings_default"] == 20
    assert status["limits"]["standings_max"] == 100
    assert status["limits"]["rally_results_default"] == 10
    assert status["limits"]["rally_results_max"] == 50
    assert status["timeout_seconds"] == 9.0
    assert status["settings"] == {"request_timeout_seconds": 9.0}
    assert "seasons.json" in status["endpoints"]["seasons"]
    assert "results.json" in status["endpoints"]["rally_results"]
    assert "no A/AAAA record" in status["dead_endpoints"]["api_wrc_com"]
    assert "403" in status["omitted_tools"]["wrc_news"]
    assert "live" in status["omitted_tools"]["live_stage_timing"].lower()
    assert any("live stage timing" in c.lower() for c in status["caveats"])
    assert any("api.wrc.com" in c for c in status["caveats"])
    assert any("2027-01-21" in note for note in status["verified_notes"])


def test_schedule_current_and_explicit_season(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(store_mod, tmp_path)
    result = store.schedule()
    assert result["ok"] is True
    assert result["season"] == 2027
    assert result["season_id"] == 50
    assert result["count"] == 3
    assert result["source_url"] == (
        "https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api/season-detail.json?seasonId=50"
    )
    first = result["rallies"][0]
    assert first == {
        "round": 1,
        "id": 698,
        "name": "Rallye Monte-Carlo",
        "country": "Monaco",
        "location": "Monaco",
        "slug": "2027-wrc-monte",
        "date_start": "2027-01-21",
        "date_end": "2027-01-24",
        "status": "upcoming",
    }
    assert result["rallies"][-1]["round"] == 15
    assert result["rallies"][-1]["id"] == 712
    assert result["rallies"][-1]["country"] == "Saudi Arabia"
    assert all(r["status"] == "upcoming" for r in result["rallies"])
    assert any("/seasons.json" in url for url, _ in calls)
    assert any("season-detail.json?seasonId=50" in url for url, _ in calls)

    season_2026 = store.schedule(season=2026)
    assert season_2026["season"] == 2026
    assert season_2026["count"] == 2
    assert season_2026["rallies"][0]["id"] == 635
    assert season_2026["rallies"][0]["round"] == 1
    assert season_2026["rallies"][0]["status"] == "completed"
    assert season_2026["rallies"][1]["name"] == "Rally Italia Sardegna"
    assert season_2026["rallies"][1]["round"] == 13

    for bad in (2017, 2030, True):
        with pytest.raises(store_mod.WrcError) as info:
            store.schedule(season=bad)
        assert info.value.reason == "invalid_season"


def test_standings_default_fallback_and_kinds(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(store_mod, tmp_path)

    # Default on 2027-01-02: 2027 has not started -> 2026 final standings with note.
    result = store.standings()
    assert result["season"] == 2026
    assert result["kind"] == "drivers"
    assert result["championship"] == {
        "id": 333,
        "name": "FIA World Rally Championship for Drivers",
        "type": "Drivers",
    }
    assert result["count"] == 3 and result["total"] == 3
    assert "2027 WRC season has not started yet" in result["note"]
    assert "first round 2027-01-21" in result["note"]
    assert "showing 2026 final drivers' standings" in result["note"]
    assert result["standings"][0] == {
        "position": 1,
        "name": "Elfyn EVANS",
        "country": "GBR",
        "manufacturer": "Toyota",
        "team": "TOYOTA GAZOO RACING WRT",
        "points": 243,
    }
    assert result["standings"][1]["name"] == "Oliver SOLBERG"
    assert result["standings"][1]["points"] == 238
    assert result["standings"][2]["name"] == "Sami PAJARI"
    assert result["source_url"] == (
        "https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api/"
        "championship-overall-results.json?championshipId=333&seasonId=47"
    )
    assert any("season-detail.json?seasonId=50" in url for url, _ in calls)
    assert any("championship-overall-results.json?championshipId=333&seasonId=47" in url for url, _ in calls)

    # limit
    limited = store.standings(season=2026, limit=2)
    assert limited["count"] == 2 and limited["total"] == 3
    assert len(limited["standings"]) == 2

    # Explicit not-yet-started season: empty list with note (2027 standings are empty upstream).
    empty = store.standings(season=2027)
    assert empty["season"] == 2027
    assert empty["kind"] == "drivers"
    assert empty["championship"]["id"] == 374
    assert empty["standings"] == []
    assert empty["count"] == 0 and empty["total"] == 0
    assert "2027 WRC season has not started yet" in empty["note"]
    assert "No drivers' standings have been published" in empty["note"]

    # Co-drivers
    codrivers = store.standings(season=2026, kind="co-drivers")
    assert codrivers["kind"] == "co-drivers"
    assert codrivers["championship"]["id"] == 334
    assert codrivers["standings"][0] == {
        "position": 1,
        "name": "Elliott EDMONDSON",
        "country": "GBR",
        "manufacturer": "Toyota",
        "points": 243,
    }
    alias = store.standings(season=2026, kind="codrivers")
    assert alias["kind"] == "co-drivers"
    assert alias["standings"][0]["name"] == "Elliott EDMONDSON"

    # Manufacturers (Constructors alias)
    manufacturers = store.standings(season=2026, kind="manufacturers")
    assert manufacturers["kind"] == "manufacturers"
    assert manufacturers["championship"]["id"] == 335
    assert manufacturers["standings"][0] == {
        "position": 1,
        "name": "TOYOTA GAZOO RACING WRT",
        "manufacturer": "Toyota",
        "points": 662,
    }
    constructors = store.standings(season=2026, kind="constructors")
    assert constructors["kind"] == "manufacturers"
    assert constructors["standings"][1]["name"] == "HYUNDAI SHELL MOBIS WORLD RALLY TEAM"
    assert constructors["standings"][1]["manufacturer"] == "Hyundai"

    with pytest.raises(store_mod.WrcError) as info:
        store.standings(season=2026, kind="teams")
    assert info.value.reason == "invalid_kind"
    for bad in (0, 101, True):
        with pytest.raises(store_mod.WrcError) as info:
            store.standings(season=2026, limit=bad)
        assert info.value.reason == "invalid_limit"


def test_standings_missing_championship(tmp_path):
    store_mod = submodule("store")
    detail = json.loads(json.dumps(SEASON_2026))
    detail["championships"] = [detail["championships"][0]]
    routes = {
        "/seasons.json": SEASONS,
        "season-detail.json?seasonId=47": detail,
    }
    store, _ = _store(store_mod, tmp_path, routes)
    with pytest.raises(store_mod.WrcError) as info:
        store.standings(season=2026, kind="co-drivers")
    assert info.value.reason == "not_found"


def test_rally_by_event_id_and_normalization(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(store_mod, tmp_path)
    result = store.rally(event_id=635)
    assert result["ok"] is True
    assert result["season"] == 2026
    assert result["season_id"] == 47
    assert result["round"] == 1
    assert result["event_id"] == 635
    assert result["rally_id"] == 703
    assert result["name"] == "Rallye Monte Carlo"
    assert result["country"] == "Monaco"
    assert result["location"] == "Gap, Provence-Alpes-Côte d'Azur"
    assert result["date_start"] == "2026-01-22"
    assert result["date_end"] == "2026-01-25"
    assert result["slug"] == "26-wrc-monte"
    assert result["status"] == "completed"
    assert result["results_provisional"] is False
    assert result["count"] == 4 and result["total"] == 4
    assert [row["position"] for row in result["results"]] == [1, 2, 3, 48]
    assert result["results"][0] == {
        "position": 1,
        "driver": "Oliver SOLBERG",
        "co_driver": "Elliott EDMONDSON",
        "entry_id": 59991,
        "car": "Toyota GR Yaris Rally1",
        "team": "TOYOTA GAZOO RACING WRT",
        "class": "Rally1",
        "time": "4:24:59.000",
        "time_ms": 15899000,
        "gap": None,
        "gap_ms": 0,
    }
    second = result["results"][1]
    assert second["driver"] == "Elfyn EVANS"
    assert second["co_driver"] == "Scott MARTIN"
    assert second["time"] == "4:25:50.800"
    assert second["gap"] == "+51.8s"
    assert second["gap_ms"] == 51800
    third = result["results"][2]
    assert third["driver"] == "Sébastien OGIER"
    assert third["time"] == "4:27:01.200"
    assert third["gap"] == "+2:02.200"
    fourth = result["results"][3]
    assert fourth["driver"] == "Local HERO"
    assert fourth["co_driver"] is None
    assert fourth["car"] == "Ford Fiesta Rally2"
    assert fourth["class"] == "Rally2"
    assert fourth["time"] == "7:32:36.400"
    assert fourth["gap"] == "+3:07:37.400"
    assert result["source_url"].endswith("/events/635/rallies/703/results.json")
    # event_id without season searched 2027 first, then 2026
    assert any("season-detail.json?seasonId=50" in url for url, _ in calls)
    assert any("season-detail.json?seasonId=47" in url for url, _ in calls)

    limited = store.rally(event_id=635, limit=2)
    assert limited["count"] == 2 and limited["total"] == 4
    assert len(limited["results"]) == 2

    with pytest.raises(store_mod.WrcError) as info:
        store.rally(event_id=635, season=2027)
    assert info.value.reason == "not_found"


def test_rally_by_name_latest_and_future(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(store_mod, tmp_path)

    # Name search checks the current season (2027) first -> upcoming Monte-Carlo.
    monte = store.rally(name="monte")
    assert monte["season"] == 2027
    assert monte["event_id"] == 698
    assert monte["rally_id"] == 781
    assert monte["status"] == "upcoming"
    assert monte["results"] == []
    assert monte["count"] == 0 and monte["total"] == 0
    assert "Rally has not started" in monte["note"]

    # "sardegna" is not in 2027 -> continues to 2026 (results endpoint 404 tolerated).
    sardegna = store.rally(name="SARDEGNA")
    assert sardegna["season"] == 2026
    assert sardegna["round"] == 13
    assert sardegna["event_id"] == 647
    assert sardegna["rally_id"] == 715
    assert sardegna["status"] == "completed"
    assert sardegna["results"] == [] and sardegna["total"] == 0
    assert "No classification has been published" in sardegna["note"]

    explicit = store.rally(name="sardegna", season=2026)
    assert explicit["event_id"] == 647

    # Default (no event_id/name): latest completed rally. 2027 has none -> 2026 Sardegna.
    latest = store.rally()
    assert latest["season"] == 2026
    assert latest["event_id"] == 647
    assert latest["name"] == "Rally Italia Sardegna"
    assert "No completed 2027 WRC rally yet" in latest["note"]
    assert "2026 Rally Italia Sardegna (round 13)" in latest["note"]

    future = store.rally(event_id=698)
    assert future["status"] == "upcoming"
    assert future["results"] == []
    assert "Rally has not started" in future["note"]

    with pytest.raises(store_mod.WrcError) as info:
        store.rally(name="does-not-exist")
    assert info.value.reason == "not_found"
    with pytest.raises(store_mod.WrcError) as info:
        store.rally(event_id=99999)
    assert info.value.reason == "not_found"
    with pytest.raises(store_mod.WrcError) as info:
        store.rally(event_id=635, name="monte")
    assert info.value.reason == "invalid_argument"
    with pytest.raises(store_mod.WrcError) as info:
        store.rally(name="   ")
    assert info.value.reason == "invalid_name"
    with pytest.raises(store_mod.WrcError) as info:
        store.rally(name="x" * 101)
    assert info.value.reason == "invalid_name"
    for bad in (0, -2, True):
        with pytest.raises(store_mod.WrcError) as info:
            store.rally(event_id=bad)
        assert info.value.reason == "invalid_event_id"
    for bad in (0, 51, True):
        with pytest.raises(store_mod.WrcError) as info:
            store.rally(event_id=635, limit=bad)
        assert info.value.reason == "invalid_limit"


def test_rally_entries_unavailable_keeps_times(tmp_path):
    store_mod = submodule("store")
    routes = dict(_routes())
    routes["events/635/rallies/703/entries.json"] = "HTTP404"
    store, _ = _store(store_mod, tmp_path, routes)
    result = store.rally(event_id=635, season=2026)
    assert result["count"] == 4
    first = result["results"][0]
    assert first["driver"] is None
    assert first["co_driver"] is None
    assert first["entry_id"] == 59991
    assert "car" not in first and "team" not in first and "class" not in first
    assert first["time"] == "4:24:59.000"
    assert "Entry list unavailable" in result["note"]


def test_helpers_and_normalization_edges():
    store_mod = submodule("store")
    assert store_mod._clean("  a\t b \n") == "a b"
    assert store_mod._to_int(True) is None
    assert store_mod._to_int("7") == 7
    assert store_mod._person_name({"fullName": " A B "}) == "A B"
    assert store_mod._person_name({"firstName": "A", "lastName": "B"}) == "A B"
    assert store_mod._person_name({"firstName": "A"}) == "A"
    assert store_mod._person_name(None) is None

    assert store_mod._format_duration(15899000) == "4:24:59.000"
    assert store_mod._format_duration(51800) == "0:51.800"
    assert store_mod._format_duration(0) == "0:00.000"
    assert store_mod._format_duration(-61000) == "-1:01.000"
    assert store_mod._format_gap(0) is None
    assert store_mod._format_gap(None) is None
    assert store_mod._format_gap(51800) == "+51.8s"
    assert store_mod._format_gap(122200) == "+2:02.200"
    assert store_mod._format_gap(11257400) == "+3:07:37.400"

    assert store_mod._duration_ms("12345") == 12345
    assert store_mod._duration_ms(True) is None
    assert store_mod._duration_ms(None) is None
    assert store_mod._iso_duration_ms("PT4H24M59S") == 15899000
    assert store_mod._iso_duration_ms("PT51.8S") == 51800
    assert store_mod._iso_duration_ms("PT2M2.2S") == 122200
    assert store_mod._iso_duration_ms("PT0S") == 0
    assert store_mod._iso_duration_ms("nonsense") is None

    assert store_mod._round_status("2027-01-21", "2027-01-24", date(2027, 1, 2)) == "upcoming"
    assert store_mod._round_status("2027-01-21", "2027-01-24", date(2027, 1, 22)) == "ongoing"
    assert store_mod._round_status("2027-01-21", "2027-01-24", date(2027, 1, 25)) == "completed"
    assert store_mod._round_status(None, None, TODAY) == "unknown"

    assert store_mod._kind_value(None) == "drivers"
    assert store_mod._kind_value("Co_Drivers") == "co-drivers"
    assert store_mod._kind_value("constructors") == "manufacturers"

    assert store_mod._norm_round({"event": {"name": "no id"}}, TODAY) is None
    row = store_mod._norm_round(
        {"order": "2", "event": {"eventId": "699", "name": " ", "startDate": "bad"}}, TODAY
    )
    assert row == {"id": 699, "name": "Unknown rally", "date_start": "bad", "date_end": None, "status": "unknown", "round": 2}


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

        store = store_mod.WrcStore(services, fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.WrcError) as info:
            store.schedule()
        assert info.value.reason == reason

    # Already-decoded payloads (list or dict) are accepted directly.
    def decode_fetch(url, headers):
        if "seasons.json" in url:
            return SEASONS
        if "season-detail.json" in url:
            return SEASON_2027
        raise AssertionError(url)

    store = store_mod.WrcStore(services, fetcher=decode_fetch, clock=lambda: NOW)
    assert store.schedule()["season"] == 2027

    # Bytes JSON payloads are decoded as well.
    def bytes_fetch(url, headers):
        if "seasons.json" in url:
            return json.dumps(SEASONS).encode("utf-8")
        return json.dumps(SEASON_2027).encode("utf-8")

    store_bytes = store_mod.WrcStore(services, fetcher=bytes_fetch, clock=lambda: NOW)
    assert store_bytes.schedule()["season"] == 2027

    # Wrong top-level shape for seasons.
    store_wrong = store_mod.WrcStore(
        services, fetcher=lambda url, headers: {"seasons": []}, clock=lambda: NOW
    )
    with pytest.raises(store_mod.WrcError) as info:
        store_wrong.schedule()
    assert info.value.reason == "bad_upstream_response"

    # Wrong season-detail shape (list instead of object).
    routes = {"/seasons.json": SEASONS, "season-detail.json?seasonId=50": []}
    store_detail, _ = _store(store_mod, tmp_path, routes)
    with pytest.raises(store_mod.WrcError) as info:
        store_detail.schedule()
    assert info.value.reason == "bad_upstream_response"

    # Wrong event shape: no rallies -> not_found.
    routes = {
        "/seasons.json": SEASONS,
        "season-detail.json?seasonId=47": SEASON_2026,
        "season-detail.json?seasonId=50": SEASON_2027,
        "events/635.json": {"eventId": 635, "rallies": []},
    }
    store4, _ = _store(store_mod, tmp_path, routes)
    with pytest.raises(store_mod.WrcError) as info:
        store4.rally(event_id=635, season=2026)
    assert info.value.reason == "not_found"


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    assert tools_mod.ScheduleParams().season is None
    assert tools_mod.StandingsParams().kind == "drivers"
    assert tools_mod.StandingsParams().limit == 20
    assert tools_mod.RallyParams().event_id is None and tools_mod.RallyParams().name is None
    assert tools_mod.RallyParams().limit == 10
    with pytest.raises(Exception):
        tools_mod.ScheduleParams(season="2027")
    with pytest.raises(Exception):
        tools_mod.StandingsParams(limit="20")
    with pytest.raises(Exception):
        tools_mod.RallyParams(event_id="635")

    def limited(self, *args, **kwargs):
        raise store_mod.WrcError("WRC: HTTP 500.", reason="http", status=500)

    monkeypatch.setattr(store_mod.WrcStore, "rally", limited)
    result = tools_mod.rally(services, tools_mod.RallyParams(event_id=635))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http"
    assert result.details["status"] == 500
    assert "500" in str(result.message)

    def invalid(self, *args, **kwargs):
        raise store_mod.WrcError("Unknown standings kind 'x'.", reason="invalid_kind")

    monkeypatch.setattr(store_mod.WrcStore, "standings", invalid)
    bad = tools_mod.standings(services, tools_mod.StandingsParams(kind="x"))
    assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_kind"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for method_name, handler in (
        ("status", lambda: tools_mod.status(services)),
        ("schedule", lambda: tools_mod.schedule(services, tools_mod.ScheduleParams())),
        ("standings", lambda: tools_mod.standings(services, tools_mod.StandingsParams())),
        ("rally", lambda: tools_mod.rally(services, tools_mod.RallyParams())),
    ):
        monkeypatch.setattr(store_mod.WrcStore, method_name, kaboom)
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
                if value == "HTTP404":
                    raise _missing(store_mod, 404)
                return value
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.WrcStore, "_fetch_json", fake_fetch)
    monkeypatch.setattr(
        store_mod.WrcStore, "_today", lambda self: date(2027, 1, 2)
    )
    monkeypatch.setattr(store_mod.WrcStore, "_year", lambda self: 2027)

    status = tools_mod.status(services)
    assert status["ok"] is True and status["plugin"] == "wrc-desk"

    sched = tools_mod.schedule(services, tools_mod.ScheduleParams())
    assert sched["season"] == 2027 and sched["count"] == 3

    standings = tools_mod.standings(services, tools_mod.StandingsParams())
    assert standings["season"] == 2026
    assert standings["standings"][0]["name"] == "Elfyn EVANS"

    rally = tools_mod.rally(services, tools_mod.RallyParams())
    assert rally["season"] == 2026 and rally["event_id"] == 647

    rally_id = tools_mod.rally(
        services, tools_mod.RallyParams(event_id=635, season=2026, limit=2)
    )
    assert rally_id["count"] == 2 and rally_id["total"] == 4

    rally_name = tools_mod.rally(services, tools_mod.RallyParams(name="sardegna"))
    assert rally_name["event_id"] == 647


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    state = {"payload": SEASON_2027, "captured": {}}

    def fake_urlopen(request, timeout=None):
        state["captured"] = {
            "url": request.full_url,
            "headers": {k.lower(): v for k, v in request.header_items()},
            "timeout": timeout,
            "method": request.get_method(),
        }
        if request.full_url.endswith("/seasons.json"):
            return _FakeResponse(SEASONS)
        return _FakeResponse(state["payload"])

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.WrcStore(services, clock=lambda: NOW)
    result = store.schedule(season=2027)
    assert result["count"] == 3
    captured = state["captured"]
    assert captured["url"] == (
        "https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api/"
        "season-detail.json?seasonId=50"
    )
    assert captured["headers"]["user-agent"] == store_mod.USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"
    assert store_mod.USER_AGENT.startswith("EvaWrcDesk/")

    # urlencode check on a championship URL (two query parameters).
    state["payload"] = SEASON_2026
    state["captured"] = {}

    def route_by_url(request, timeout=None):
        state["captured"] = {"url": request.full_url}
        if request.full_url.endswith("/seasons.json"):
            return _FakeResponse(SEASONS)
        if "championship-detail" in request.full_url:
            return _FakeResponse(CHAMP_DETAIL_333)
        if "championship-overall-results" in request.full_url:
            return _FakeResponse(CHAMP_OVERALL_333)
        return _FakeResponse(SEASON_2026)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", route_by_url)
    standings = store.standings(season=2026)
    assert standings["standings"][0]["name"] == "Elfyn EVANS"
    assert "championshipId=333&seasonId=47" in state["captured"]["url"]

    # A fresh store (empty per-instance memo) is needed for each transport-error path.
    def http_error(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 500, "Server Error", {}, io.BytesIO(b"upstream exploded")
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    fresh = store_mod.WrcStore(services, clock=lambda: NOW)
    with pytest.raises(store_mod.WrcError) as info:
        fresh.schedule(season=2027)
    assert info.value.reason == "http" and info.value.status == 500
    assert "HTTP 500" in str(info.value)
    assert "upstream exploded" in str(info.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    fresh = store_mod.WrcStore(services, clock=lambda: NOW)
    with pytest.raises(store_mod.WrcError) as info:
        fresh.schedule(season=2027)
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    fresh = store_mod.WrcStore(services, clock=lambda: NOW)
    with pytest.raises(store_mod.WrcError) as info:
        fresh.schedule(season=2027)
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"   "),
    )
    fresh = store_mod.WrcStore(services, clock=lambda: NOW)
    with pytest.raises(store_mod.WrcError) as info:
        fresh.schedule(season=2027)
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(SEASON_2027),
    )
    fresh = store_mod.WrcStore(services, clock=lambda: NOW)
    with pytest.raises(store_mod.WrcError) as info:
        fresh.schedule(season=2027)
    assert info.value.reason == "too_large"

    with pytest.raises(store_mod.WrcError) as info:
        fresh._fetch_json("test", "http://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api/seasons.json")
    assert info.value.reason == "invalid_url"


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="wrc-desk", services=services)

    root_cmd = _cli_handler(module, "wrc")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva wrc status" in root_result.text
    assert "season-detail.json" in root_result.text

    status_cmd = _cli_handler(module, "wrc status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "WRC Desk 0.1.0" in status_result.text
    assert "2018-2027" in status_result.text
    assert "dead: api.wrc.com" in status_result.text
    json_status = status_cmd(ctx, {"json": True})
    assert json_status.status == 0
    parsed = json.loads(json_status.text)
    assert parsed["ok"] is True and parsed["plugin"] == "wrc-desk"

    def fake_fetch(self, source, url):
        for marker, value in _routes().items():
            if marker in url:
                if value == "HTTP404":
                    raise _missing(store_mod, 404)
                return value
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.WrcStore, "_fetch_json", fake_fetch)
    monkeypatch.setattr(store_mod.WrcStore, "_today", lambda self: date(2027, 1, 2))
    monkeypatch.setattr(store_mod.WrcStore, "_year", lambda self: 2027)

    schedule_cmd = _cli_handler(module, "wrc schedule")
    human = schedule_cmd(ctx, {"season": None, "json": False})
    assert human.status == 0
    assert "WRC 2027 World Rally Championship: 3 rally(ies)" in human.text
    assert "R1 · #698 Rallye Monte-Carlo · Monaco · Monaco · 2027-01-21 → 2027-01-24 [upcoming]" in human.text

    sched_json = schedule_cmd(ctx, {"season": 2026, "json": True})
    assert sched_json.status == 0
    payload = json.loads(sched_json.text)
    assert payload["season"] == 2026 and payload["rallies"][0]["status"] == "completed"

    bad_schedule = schedule_cmd(ctx, {"season": 2017, "json": False})
    assert bad_schedule.status == 1 and bad_schedule.text.startswith("✗")

    standings_cmd = _cli_handler(module, "wrc standings")
    standings_human = standings_cmd(
        ctx, {"kind": "drivers", "season": None, "limit": 20, "json": False}
    )
    assert standings_human.status == 0
    assert "WRC 2026 drivers standings" in standings_human.text
    assert "1. Elfyn EVANS" in standings_human.text
    assert "243 pts" in standings_human.text
    assert "Note: The 2027 WRC season has not started yet" in standings_human.text

    standings_json = standings_cmd(
        ctx, {"kind": "manufacturers", "season": 2026, "limit": 1, "json": True}
    )
    assert standings_json.status == 0
    payload = json.loads(standings_json.text)
    assert payload["kind"] == "manufacturers"
    assert payload["count"] == 1 and payload["total"] == 2
    assert payload["standings"][0]["name"] == "TOYOTA GAZOO RACING WRT"

    bad_kind = standings_cmd(
        ctx, {"kind": "teams", "season": 2026, "limit": 20, "json": False}
    )
    assert bad_kind.status == 1 and bad_kind.text.startswith("✗")

    rally_cmd = _cli_handler(module, "wrc rally")
    rally_human = rally_cmd(
        ctx,
        {"event_id": 635, "name": None, "season": 2026, "limit": 10, "json": False},
    )
    assert rally_human.status == 0
    assert "WRC 2026 R1 · Rallye Monte Carlo" in rally_human.text
    assert "P1  Oliver SOLBERG / Elliott EDMONDSON" in rally_human.text
    assert "4:24:59.000" in rally_human.text
    assert "P2  Elfyn EVANS / Scott MARTIN" in rally_human.text
    assert "+51.8s" in rally_human.text

    rally_json = rally_cmd(
        ctx,
        {"event_id": None, "name": "monte", "season": None, "limit": 10, "json": True},
    )
    assert rally_json.status == 0
    payload = json.loads(rally_json.text)
    assert payload["event_id"] == 698 and payload["status"] == "upcoming"
    assert payload["results"] == []
    assert "Rally has not started" in payload["note"]

    rally_empty = rally_cmd(
        ctx,
        {"event_id": 698, "name": None, "season": None, "limit": 10, "json": False},
    )
    assert rally_empty.status == 0
    assert "No results published yet." in rally_empty.text

    both = rally_cmd(
        ctx,
        {"event_id": 635, "name": "monte", "season": 2026, "limit": 10, "json": False},
    )
    assert both.status == 1 and both.text.startswith("✗")

    missing = rally_cmd(
        ctx,
        {"event_id": None, "name": "zzz", "season": None, "limit": 10, "json": False},
    )
    assert missing.status == 1 and missing.text.startswith("✗")

    def boom(self, *args, **kwargs):
        raise RuntimeError("exploded")

    monkeypatch.setattr(store_mod.WrcStore, "schedule", boom)
    failed = schedule_cmd(ctx, {"season": 2026, "json": False})
    assert failed.status == 1 and failed.text.startswith("✗") and "RuntimeError" in failed.text
