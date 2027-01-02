"""Sports Desk tests: ESPN primary data, team/standings shapes and CLI (offline)."""

from __future__ import annotations

import json
import urllib.parse
from datetime import date

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from sports_desk_fixtures import (
    F1_STANDINGS,
    FakeFetcher,
    MLB_SCHEDULE,
    MLB_STANDINGS,
    MLB_TEAMS,
    NFL_EVENT,
    NFL_STANDINGS,
    NFL_TEAMS,
    NHL_SCOREBOARD,
    NHL_STANDINGS,
    make_event,
    services_for,
)
from sports_desk_test_support import ROOT, load_package, submodule


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["sports_scoreboard", "sports_standings", "sports_status", "sports_teams"]
    for tool in module.plugin.tools:
        assert tool.toolset == "sports"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: sports-desk" in text
    assert "label: Sports Desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "request_timeout_seconds:" in text and "default: 20" in text
    assert "site.api.espn.com" in text
    assert "site.web.api.espn.com" in text
    assert "statsapi.mlb.com" in text
    assert "api-web.nhle.com" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert {
        "sports",
        "sports status",
        "sports scores",
        "sports standings",
        "sports teams",
    } <= cli_names


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_payload_is_offline(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.status(services_for(tmp_path))
    assert result["ok"] is True
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 20
    assert result["supported_leagues"] == [
        "nfl", "nba", "wnba", "mlb", "nhl", "mls", "epl",
        "laliga", "champions", "ncaaf", "ncaab", "ufc", "f1", "golf",
    ]
    assert result["leagues"]["nfl"] == {
        "label": "NFL",
        "sport": "football",
        "league": "nfl",
        "kind": "team",
    }
    assert result["leagues"]["champions"] == {
        "label": "UEFA Champions League",
        "sport": "soccer",
        "league": "uefa.champions",
        "kind": "team",
    }
    espn = result["sources"]["espn"]
    assert espn["role"] == "primary"
    assert espn["hosts"] == ["https://site.api.espn.com", "https://site.web.api.espn.com"]
    assert "/apis/site/v2/sports/{sport}/{league}/scoreboard?dates=YYYYMMDD" in espn["scoreboard_url"]
    assert "/apis/v2/sports/{sport}/{league}/standings" in espn["standings_url"]
    assert "/apis/site/v2/sports/{sport}/{league}/teams" in espn["teams_url"]
    assert result["sources"]["mlb_statsapi"]["leagues"] == ["mlb"]
    assert result["sources"]["nhl_api"]["leagues"] == ["nhl"]
    assert any("2027-01-02" in note for note in result["verified_notes"])
    assert fake.calls == []


@pytest.mark.parametrize(
    "setting, expected",
    [(33, 33), (1, 5), (500, 120), ("bad", 20), (None, 20)],
)
def test_status_timeout_setting(tmp_path, setting, expected):
    store = submodule("store")
    settings = {} if setting is None else {"request_timeout_seconds": setting}
    assert store.status(services_for(tmp_path, settings=settings))["timeout_seconds"] == expected


# ── scoreboard ────────────────────────────────────────────────────────────────


def test_scoreboard_normalizes_espn_games(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("football/nfl/scoreboard", {"events": [NFL_EVENT]})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "NFL", "2027-01-02")
    assert result["ok"] is True
    assert result["league"] == "nfl"
    assert result["label"] == "NFL"
    assert result["date"] == "2027-01-02"
    assert result["source"] == "ESPN"
    assert result["count"] == 1
    assert result["note"] == ""
    game = result["games"][0]
    assert game == {
        "league": "nfl",
        "id": "401873160",
        "date": "2027-01-02T21:30Z",
        "status": "upcoming",
        "status_detail": "Sat, January 2nd at 4:30 PM EST",
        "name": "Washington Commanders at Jacksonville Jaguars",
        "home": {"name": "Jacksonville Jaguars", "abbr": "JAX", "score": 0},
        "away": {"name": "Washington Commanders", "abbr": "WSH", "score": 0},
        "venue": "EverBank Stadium",
    }
    call = fake.calls[0]
    assert call["url"].startswith(
        "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?"
    )
    assert _query(call["url"]) == {"dates": ["20270102"]}
    assert call["timeout"] == 20
    assert call["method"] == "GET"


@pytest.mark.parametrize(
    "kwargs, expected_status",
    [
        ({"state": "in", "completed": False, "description": "In Progress", "detail": "Q3 2:15"}, "live"),
        (
            {"state": "post", "completed": True, "description": "Final", "detail": "Final"},
            "final",
        ),
        (
            {
                "state": "post",
                "completed": False,
                "description": "Postponed",
                "detail": "Sat, January 2nd at 4:30 PM EST",
            },
            "postponed",
        ),
        (
            {"state": "pre", "completed": False, "description": "Canceled", "detail": "Canceled"},
            "canceled",
        ),
        (
            {"state": "pre", "completed": False, "description": "Delayed", "detail": "Delayed"},
            "delayed",
        ),
    ],
)
def test_scoreboard_status_mapping(tmp_path, monkeypatch, kwargs, expected_status):
    store = submodule("store")
    event = make_event(**kwargs)
    fake = FakeFetcher([("football/nfl/scoreboard", {"events": [event]})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "nfl", "2027-01-02")
    game = result["games"][0]
    assert game["status"] == expected_status
    assert game["status_detail"] == kwargs["detail"]


def test_scoreboard_individual_sport_mapping(tmp_path, monkeypatch):
    store = submodule("store")
    f1_event = {
        "id": "600063500",
        "date": "2027-03-12T11:30Z",
        "name": "Gulf Air Bahrain Grand Prix",
        "shortName": "Gulf Air Bahrain GP",
        "status": {
            "clock": 0.0,
            "displayClock": "0:00",
            "period": 0,
            "type": {
                "id": "1",
                "name": "STATUS_SCHEDULED",
                "state": "pre",
                "completed": False,
                "description": "Scheduled",
                "detail": "Fri, March 12th at 6:30 AM EST",
                "shortDetail": "3/12 - 6:30 AM EST",
            },
        },
        "competitions": [
            {
                "id": "600063500",
                "date": "2027-03-12T11:30Z",
                "venue": {"fullName": "Bahrain International Circuit"},
                "competitors": [],
                "status": {
                    "clock": 0.0,
                    "displayClock": "0:00",
                    "period": 0,
                    "type": {
                        "id": "1",
                        "name": "STATUS_SCHEDULED",
                        "state": "pre",
                        "completed": False,
                        "description": "Scheduled",
                        "detail": "Fri, March 12th at 6:30 AM EST",
                        "shortDetail": "3/12 - 6:30 AM EST",
                    },
                },
            }
        ],
    }
    fake = FakeFetcher([("racing/f1/scoreboard", {"events": [f1_event]})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "f1", "2027-03-12")
    game = result["games"][0]
    assert game["home"] is None and game["away"] is None
    assert game["name"] == "Gulf Air Bahrain Grand Prix"
    assert game["venue"] == "Bahrain International Circuit"


def test_scoreboard_ufc_athlete_order(tmp_path, monkeypatch):
    store = submodule("store")
    ufc_event = {
        "id": "600062421",
        "date": "2027-01-16T22:00Z",
        "name": "UFC Fight Night: Rodriguez vs. Garcia",
        "shortName": "UFC Fight Night",
        "status": {
            "type": {"state": "pre", "description": "Scheduled", "detail": "Sat, January 16th at 5:00 PM EST"}
        },
        "competitions": [
            {
                "id": "600062421",
                "competitors": [
                    {"order": "2", "athlete": {"displayName": "Jackson McVey"}},
                    {"order": "1", "athlete": {"displayName": "Douglas da Lapa"}},
                ],
                "status": {
                    "type": {"state": "pre", "description": "Scheduled", "detail": "Sat, January 16th at 5:00 PM EST"}
                },
            }
        ],
    }
    fake = FakeFetcher([("mma/ufc/scoreboard", {"events": [ufc_event]})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "ufc", "2027-01-16")
    game = result["games"][0]
    # order "1" sorts before "2": home is order 1, away is order 2
    assert game["home"]["name"] == "Douglas da Lapa"
    assert game["away"]["name"] == "Jackson McVey"
    assert game["home"]["score"] is None and game["away"]["score"] is None


def test_scoreboard_empty_is_honest(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("baseball/mlb/scoreboard", {"events": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "mlb", "2027-01-02")
    assert result["games"] == []
    assert result["count"] == 0
    assert "No MLB games or events were returned for 2027-01-02" in result["note"]
    assert fake.calls[0]["url"].startswith(
        "https://site.api.espn.com/apis/site/v2/sports/baseball/mlb/scoreboard?"
    )


def test_scoreboard_default_date_uses_today_utc(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    fake = FakeFetcher([("scoreboard", {"events": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "nba")
    assert result["date"] == "2027-01-02"
    assert _query(fake.calls[0]["url"]) == {"dates": ["20270102"]}


def test_scoreboard_host_fallback(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                "site.api.espn.com",
                store.SportsError("Sports request failed (HTTP 403): Access Denied", reason="http_error", status=403),
            ),
            ("site.web.api.espn.com", {"events": [NFL_EVENT]}),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "nfl", "2027-01-02")
    assert result["source"] == "ESPN"
    assert result["count"] == 1
    assert "site.api.espn.com" in result["note"]
    assert "site.web.api.espn.com" in result["note"]
    hosts = [urllib.parse.urlsplit(call["url"]).netloc for call in fake.calls]
    assert hosts == ["site.api.espn.com", "site.web.api.espn.com"]


def test_scoreboard_non_retryable_error(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("site.api.espn.com", store.SportsError("not found", reason="http_error", status=404))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.SportsError) as info:
        store.scoreboard(services_for(tmp_path), "nba", "2027-01-02")
    assert info.value.status == 404
    assert len(fake.calls) == 1


# ── standings ─────────────────────────────────────────────────────────────────


def test_standings_groups_and_rows(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("football/nfl/standings", NFL_STANDINGS)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(services_for(tmp_path), "nfl")
    assert result["ok"] is True
    assert result["league"] == "nfl"
    assert result["season"] == "2026"
    assert result["source"] == "ESPN"
    assert result["count"] == 2
    assert result["total_rows"] == 2
    assert result["truncated"] is False
    assert result["limit"] == 100
    groups = result["groups"]
    assert [group["name"] for group in groups] == [
        "American Football Conference",
        "National Football Conference",
    ]
    first = groups[0]
    assert first["abbr"] == "AFC"
    assert first["rows"] == [
        {
            "team": "Buffalo Bills",
            "abbr": "BUF",
            "id": "2",
            "stats": {"wins": "13", "losses": "2", "playoffSeed": "1"},
        }
    ]
    assert fake.calls[0]["url"].startswith("https://site.api.espn.com/apis/v2/sports/football/nfl/standings")


def test_standings_limit_truncates(tmp_path, monkeypatch):
    store = submodule("store")
    payload = {
        "season": {"year": 2026},
        "children": [
            {
                "name": "Group A",
                "abbreviation": "A",
                "standings": {
                    "entries": [
                        {"team": {"displayName": f"A{i}", "abbreviation": f"A{i}"}, "stats": []}
                        for i in range(3)
                    ]
                },
            },
            {
                "name": "Group B",
                "abbreviation": "B",
                "standings": {
                    "entries": [
                        {"team": {"displayName": f"B{i}", "abbreviation": f"B{i}"}, "stats": []}
                        for i in range(2)
                    ]
                },
            },
        ],
    }
    fake = FakeFetcher([("football/nfl/standings", payload)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(services_for(tmp_path), "nfl", 4)
    assert result["count"] == 4
    assert result["total_rows"] == 5
    assert result["truncated"] is True
    assert [len(group["rows"]) for group in result["groups"]] == [3, 1]
    assert "Showing 4 of 5 rows" in result["note"]


def test_standings_f1_athlete_rows(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("racing/f1/standings", F1_STANDINGS)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(services_for(tmp_path), "f1")
    assert result["source"] == "ESPN"
    driver = result["groups"][0]
    assert driver["name"] == "Driver Standings"
    assert driver["rows"] == [
        {
            "team": "Kimi Antonelli",
            "abbr": "ANT",
            "id": "5829",
            "stats": {"rank": "1", "championshipPts": "442"},
        }
    ]
    constructor = result["groups"][1]
    assert constructor["rows"][0] == {
        "team": "Mercedes",
        "abbr": "LP",
        "id": "106893",
        "stats": {"rank": "1", "points": "736"},
    }


def test_standings_empty_is_honest(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("mma/ufc/standings", {"children": [], "season": {"year": 2027}})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(services_for(tmp_path), "ufc")
    assert result["groups"] == []
    assert result["count"] == 0
    assert result["total_rows"] == 0
    assert "No standings were returned for UFC" in result["note"]


@pytest.mark.parametrize("bad", [0, 401, -1, True, 1.5, "x"])
def test_standings_limit_validation(tmp_path, bad):
    store = submodule("store")
    with pytest.raises(store.SportsError) as info:
        store.standings(services_for(tmp_path), "nfl", bad)
    assert info.value.reason == "invalid_limit"


# ── teams ─────────────────────────────────────────────────────────────────────


def test_teams_normalizes_and_sorts(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("football/nfl/teams", NFL_TEAMS)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.teams(services_for(tmp_path), "nfl")
    assert result["source"] == "ESPN"
    assert result["count"] == 1
    assert result["teams"] == [
        {
            "id": "22",
            "name": "Arizona Cardinals",
            "abbr": "ARI",
            "location": "Arizona",
            "nickname": "Cardinals",
            "slug": "arizona-cardinals",
        }
    ]


def test_teams_empty_for_individual_sport(tmp_path, monkeypatch):
    store = submodule("store")
    empty_payload = {"sports": [{"leagues": [{"teams": []}]}]}
    fake = FakeFetcher([("mma/ufc/teams", empty_payload)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.teams(services_for(tmp_path), "ufc")
    assert result["teams"] == []
    assert result["count"] == 0
    assert "no team list for UFC" in result["note"]


def test_teams_dedupes_ids(tmp_path, monkeypatch):
    store = submodule("store")
    payload = {
        "sports": [
            {
                "leagues": [
                    {
                        "teams": [
                            {
                                "team": {
                                    "id": "22",
                                    "displayName": "Arizona Cardinals",
                                    "abbreviation": "ARI",
                                    "location": "Arizona",
                                    "name": "Cardinals",
                                    "slug": "arizona-cardinals",
                                }
                            },
                            {
                                "team": {
                                    "id": "22",
                                    "displayName": "Arizona Cardinals",
                                    "abbreviation": "ARI",
                                    "location": "Arizona",
                                    "name": "Cardinals",
                                    "slug": "arizona-cardinals",
                                }
                            },
                        ]
                    }
                ]
            }
        ]
    }
    fake = FakeFetcher([("football/nfl/teams", payload)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.teams(services_for(tmp_path), "nfl")
    assert result["count"] == 1


# ── tools and CLI ─────────────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("football/nfl/scoreboard", {"events": [NFL_EVENT]}),
            ("football/nfl/standings", NFL_STANDINGS),
            ("football/nfl/teams", NFL_TEAMS),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="sports-desk") as host:
        status = host.call_tool("sports_status", {})
        assert status["ok"] is True and status["keyless"] is True
        scores = host.call_tool("sports_scoreboard", {"league": "nfl", "date": "2027-01-02"})
        assert scores["count"] == 1
        assert scores["games"][0]["home"]["abbr"] == "JAX"
        table = host.call_tool("sports_standings", {"league": "nfl"})
        assert table["count"] == 2
        teams = host.call_tool("sports_teams", {"league": "nfl"})
        assert teams["count"] == 1
        with pytest.raises(ArgumentError):
            host.call_tool("sports_scoreboard", {"league": "nfl", "extra": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("sports_scoreboard", {"league": 42})


def test_handlers_return_toolerror(tmp_path):
    store = submodule("store")
    tools = submodule("tools")
    services = services_for(tmp_path)
    bad_league = tools.handle_scoreboard(
        services, tools.ScoreboardParams(league="cricket")
    )
    assert isinstance(bad_league, ToolError)
    assert bad_league.details["reason"] == "invalid_league"
    assert "Supported leagues" in bad_league.message
    blank = tools.handle_teams(services, tools.TeamsParams(league="  "))
    assert isinstance(blank, ToolError) and blank.details["reason"] == "invalid_league"
    bad_date = tools.handle_scoreboard(
        services, tools.ScoreboardParams(league="nfl", date="2027-02-30")
    )
    assert isinstance(bad_date, ToolError) and bad_date.details["reason"] == "invalid_date"
    bad_limit = tools.handle_standings(
        services, tools.StandingsParams(league="nfl", limit=0)
    )
    assert isinstance(bad_limit, ToolError) and bad_limit.details["reason"] == "invalid_limit"
    for error in (bad_league, blank, bad_date, bad_limit):
        assert all(
            isinstance(value, (str, int, float, bool, type(None)))
            for value in error.details.values()
        )


def test_handler_unexpected_error_is_toolerror(tmp_path, monkeypatch):
    tools = submodule("tools")

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(tools, "_scoreboard", boom)
    result = tools.handle_scoreboard(
        services_for(tmp_path), tools.ScoreboardParams(league="nfl")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("football/nfl/scoreboard", {"events": [NFL_EVENT]}),
            ("football/nfl/standings", NFL_STANDINGS),
            ("football/nfl/teams", NFL_TEAMS),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="sports-desk") as host:
        root = host.run_command("sports", {})
        assert root.status == 0 and "Usage:" in root.text
        status_json = host.run_command("sports status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["keyless"] is True
        status_text = host.run_command("sports status", {})
        assert "Sports desk:" in status_text.text
        scores_json = host.run_command(
            "sports scores", {"league": "nfl", "date": "2027-01-02", "json": True}
        )
        assert scores_json.status == 0
        payload = json.loads(scores_json.text)
        assert payload["count"] == 1
        scores_text = host.run_command(
            "sports scores", {"league": "nfl", "date": "2027-01-02"}
        )
        assert "[upcoming] WSH 0 @ JAX 0" in scores_text.text
        assert "EverBank Stadium" in scores_text.text
        standings_json = host.run_command("sports standings", {"league": "nfl", "json": True})
        assert standings_json.status == 0 and json.loads(standings_json.text)["count"] == 2
        standings_text = host.run_command("sports standings", {"league": "nfl"})
        assert "Buffalo Bills" in standings_text.text
        assert "American Football Conference" in standings_text.text
        teams_text = host.run_command("sports teams", {"league": "nfl"})
        assert "ARI — Arizona Cardinals" in teams_text.text
        teams_json = host.run_command("sports teams", {"league": "nfl", "json": True})
        assert json.loads(teams_json.text)["count"] == 1
        missing = host.run_command("sports scores", {})
        assert missing.status == 1 and missing.text.startswith("✗")
        bad_league = host.run_command("sports teams", {"league": "cricket"})
        assert bad_league.status == 1 and bad_league.text.startswith("✗")
        bad_date = host.run_command(
            "sports scores", {"league": "nfl", "date": "2027-02-30"}
        )
        assert bad_date.status == 1 and bad_date.text.startswith("✗")
        bad_limit = host.run_command("sports standings", {"league": "nfl", "limit": 0})
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
