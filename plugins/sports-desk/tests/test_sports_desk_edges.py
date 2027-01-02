"""Sports Desk edge tests: MLB/NHL fallbacks, fetch_json guards and validation."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

import pytest
from hermes_sdk import ToolError

from sports_desk_fixtures import (
    FakeFetcher,
    MLB_SCHEDULE,
    MLB_STANDINGS,
    MLB_TEAMS,
    NHL_SCOREBOARD,
    NHL_STANDINGS,
    services_for,
)
from sports_desk_test_support import submodule

SPORTS = submodule("store")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _blocked() -> "SPORTS.SportsError":
    return SPORTS.SportsError(
        "Sports request failed (HTTP 403): Access Denied",
        reason="http_error",
        status=403,
    )


ESPN_BLOCKED = [
    ("site.api.espn.com", _blocked()),
    ("site.web.api.espn.com", _blocked()),
]


# ── MLB StatsAPI fallback ─────────────────────────────────────────────────────


def test_fallback_to_mlb_scoreboard(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(ESPN_BLOCKED + [("statsapi.mlb.com/api/v1/schedule", MLB_SCHEDULE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "mlb", "2026-07-04")
    assert result["source"] == "MLB StatsAPI"
    assert result["count"] == 1
    assert "ESPN unavailable" in result["note"]
    assert "MLB StatsAPI fallback" in result["note"]
    assert result["games"] == [
        {
            "league": "mlb",
            "id": "822716",
            "date": "2026-07-04T15:05:00Z",
            "status": "final",
            "status_detail": "Final",
            "name": "Pittsburgh Pirates at Washington Nationals",
            "home": {"name": "Washington Nationals", "abbr": "WSH", "score": 1},
            "away": {"name": "Pittsburgh Pirates", "abbr": "PIT", "score": 7},
            "venue": "Nationals Park",
        }
    ]
    assert len(fake.calls) == 3
    mlb_call = fake.calls[2]
    assert mlb_call["url"].startswith("https://statsapi.mlb.com/api/v1/schedule?")
    assert _query(mlb_call["url"]) == {
        "sportId": ["1"],
        "date": ["2026-07-04"],
        "hydrate": ["team,linescore"],
    }


def test_fallback_to_mlb_scoreboard_empty_day(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(ESPN_BLOCKED + [("statsapi.mlb.com/api/v1/schedule", {"dates": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "mlb", "2027-01-02")
    assert result["source"] == "MLB StatsAPI"
    assert result["games"] == [] and result["count"] == 0
    assert "No MLB games were returned for 2027-01-02" in result["note"]
    assert "MLB StatsAPI fallback" in result["note"]


def test_fallback_to_mlb_teams(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(ESPN_BLOCKED + [("statsapi.mlb.com/api/v1/teams", MLB_TEAMS)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.teams(services_for(tmp_path), "mlb")
    assert result["source"] == "MLB StatsAPI"
    assert result["count"] == 1
    assert result["teams"] == [
        {
            "id": "133",
            "name": "Athletics",
            "abbr": "ATH",
            "location": "Sacramento",
            "nickname": "Athletics",
            "league": "American League",
            "division": "American League West",
        }
    ]
    assert _query(fake.calls[2]["url"]) == {"sportId": ["1"]}


def test_mlb_standings_falls_back_to_previous_season(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))

    def route(url):
        return {"records": []} if "season=2027" in url else MLB_STANDINGS

    fake = FakeFetcher(ESPN_BLOCKED + [("statsapi.mlb.com/api/v1/standings", route)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(services_for(tmp_path), "mlb")
    assert result["source"] == "MLB StatsAPI"
    assert result["season"] == "2026"
    assert "showing 2026 standings" in result["note"]
    assert "MLB StatsAPI fallback" in result["note"]
    assert result["count"] == 1 and result["total_rows"] == 1
    group = result["groups"][0]
    assert group["name"] == "American League East"
    assert group["abbr"] == "ALE"
    row = group["rows"][0]
    assert row["team"] == "Tampa Bay Rays"
    assert row["abbr"] == "TB"
    assert row["id"] == "139"
    assert row["stats"]["wins"] == "98"
    assert row["stats"]["winPercent"] == ".605"
    assert row["stats"]["streak"] == "L1"
    standings_calls = [call for call in fake.calls if "statsapi.mlb.com/api/v1/standings" in call["url"]]
    assert len(standings_calls) == 2
    first_query = _query(standings_calls[0]["url"])
    second_query = _query(standings_calls[1]["url"])
    assert first_query["season"] == ["2027"]
    assert second_query["season"] == ["2026"]
    assert first_query["leagueId"] == ["103,104"]
    assert first_query["standingsTypes"] == ["regularSeason"]
    assert first_query["hydrate"] == ["division"]


def test_mlb_fallback_failure_reports_both(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        ESPN_BLOCKED
        + [("statsapi.mlb.com", store.SportsError("timed out", reason="network_error"))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_scoreboard(
        services_for(tmp_path), tools.ScoreboardParams(league="mlb", date="2026-07-04")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "upstream_error"
    assert "ESPN failed" in result.message
    assert "MLB StatsAPI fallback also failed" in result.message


# ── NHL API fallback ──────────────────────────────────────────────────────────


def test_fallback_to_nhl_scoreboard(tmp_path, monkeypatch):
    store = submodule("store")
    nhl_payload = {
        "gamesByDate": [
            {"date": "2027-01-01", "games": [{"id": 2026020650, "gameState": "FUT"}]},
            {
                "date": "2027-01-02",
                "games": [
                    NHL_SCOREBOARD["gamesByDate"][1]["games"][0],
                    {
                        "id": 2026020657,
                        "startTimeUTC": "2027-01-02T20:00:00Z",
                        "gameState": "LIVE",
                        "gameScheduleState": "OK",
                        "awayTeam": {
                            "id": 1,
                            "abbrev": "BOS",
                            "name": {"default": "Boston Bruins"},
                            "score": 2,
                        },
                        "homeTeam": {
                            "id": 2,
                            "abbrev": "NYR",
                            "name": {"default": "New York Rangers"},
                            "score": 1,
                        },
                        "venue": {"default": "Madison Square Garden"},
                    },
                    {
                        "id": 2026020658,
                        "startTimeUTC": "2027-01-02T22:00:00Z",
                        "gameState": "FINAL",
                        "gameScheduleState": "OK",
                        "awayTeam": {
                            "id": 3,
                            "abbrev": "TOR",
                            "name": {"default": "Toronto Maple Leafs"},
                            "score": 3,
                        },
                        "homeTeam": {
                            "id": 4,
                            "abbrev": "MTL",
                            "name": {"default": "Montréal Canadiens"},
                            "score": 4,
                        },
                        "venue": {"default": "Bell Centre"},
                    },
                ],
            },
        ]
    }
    fake = FakeFetcher(ESPN_BLOCKED + [("api-web.nhle.com/v1/scoreboard/2027-01-02", nhl_payload)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "nhl", "2027-01-02")
    assert result["source"] == "NHL API"
    assert result["count"] == 3
    assert "NHL API fallback" in result["note"]
    assert all(game["league"] == "nhl" for game in result["games"])
    assert [game["status"] for game in result["games"]] == ["upcoming", "live", "final"]
    first = result["games"][0]
    assert first["home"] == {"name": "Florida Panthers", "abbr": "FLA", "score": None}
    assert first["away"] == {"name": "Montréal Canadiens", "abbr": "MTL", "score": None}
    assert first["venue"] == "Amerant Bank Arena"
    assert first["date"] == "2027-01-02T18:00:00Z"
    live = result["games"][1]
    assert live["home"]["score"] == 1 and live["away"]["score"] == 2
    assert live["status_detail"] == "Live"
    final = result["games"][2]
    assert final["home"]["score"] == 4 and final["away"]["score"] == 3
    assert final["status_detail"] == "Final"
    assert fake.calls[2]["url"] == "https://api-web.nhle.com/v1/scoreboard/2027-01-02"


def test_fallback_to_nhl_standings(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    fake = FakeFetcher(
        ESPN_BLOCKED + [("api-web.nhle.com/v1/standings/2027-01-02", NHL_STANDINGS)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(services_for(tmp_path), "nhl")
    assert result["source"] == "NHL API"
    assert "NHL API fallback" in result["note"]
    assert result["count"] == 1
    group = result["groups"][0]
    assert group["name"] == "Metropolitan"
    assert group["abbr"] == "M"
    row = group["rows"][0]
    assert row["team"] == "Carolina Hurricanes"
    assert row["abbr"] == "CAR"
    assert row["id"] is None
    assert row["stats"]["points"] == "65"
    assert row["stats"]["wins"] == "31"
    assert row["stats"]["goalDifferential"] == "81"
    assert row["stats"]["streak"] == "W"


def test_fallback_to_nhl_teams(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    fake = FakeFetcher(
        ESPN_BLOCKED + [("api-web.nhle.com/v1/standings/2027-01-02", NHL_STANDINGS)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.teams(services_for(tmp_path), "nhl")
    assert result["source"] == "NHL API"
    assert result["count"] == 1
    assert result["teams"] == [
        {
            "id": None,
            "name": "Carolina Hurricanes",
            "abbr": "CAR",
            "location": None,
            "nickname": None,
            "slug": None,
        }
    ]


def test_nhl_fallback_failure_reports_both(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        ESPN_BLOCKED + [("api-web.nhle.com", store.SportsError("dns fail", reason="network_error"))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_teams(
        services_for(tmp_path), tools.TeamsParams(league="nhl")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "upstream_error"
    assert "NHL API fallback also failed" in result.message


def test_all_espn_hosts_fail_message(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(ESPN_BLOCKED)
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.SportsError) as info:
        store.scoreboard(services_for(tmp_path), "nba", "2027-01-02")
    assert info.value.reason == "http_error"
    assert info.value.status == 403
    assert "all hosts" in str(info.value).lower()
    assert len(fake.calls) == 2


# ── date validation ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bad",
    ["2027-2-3", "20270203", "2027-02-30", "1899-12-31", "2101-01-01", "not-a-date"],
)
def test_bad_date_is_toolerror_without_network(tmp_path, monkeypatch, bad):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_scoreboard(
        services_for(tmp_path), tools.ScoreboardParams(league="nfl", date=bad)
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_date"
    assert fake.calls == []


def test_blank_date_defaults_to_today(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    fake = FakeFetcher([("scoreboard", {"events": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.scoreboard(services_for(tmp_path), "nfl", "   ")
    assert result["date"] == "2027-01-02"


# ── fetch_json ────────────────────────────────────────────────────────────────


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_json_refuses_non_https_and_unlisted_hosts():
    store = submodule("store")
    for url in (
        "http://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard",
        "https://example.com/scoreboard",
        "https://user:pass@site.api.espn.com/scoreboard",
    ):
        with pytest.raises(store.SportsError) as info:
            store.fetch_json("GET", url)
        assert info.value.reason == "invalid_url"


def test_fetch_json_returns_parsed_json_with_timeout_and_user_agent(monkeypatch):
    store = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["method"] = request.get_method()
        return _FakeUrlResponse(b'{"events": []}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    data = store.fetch_json(
        "GET",
        "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates=20270102",
        timeout=12.5,
    )
    assert data == {"events": []}
    assert captured["timeout"] == 12.5
    assert captured["method"] == "GET"
    assert captured["headers"]["user-agent"] == store.USER_AGENT
    assert captured["headers"]["accept"] == "application/json"


def test_fetch_json_maps_http_and_network_errors(monkeypatch):
    store = submodule("store")

    def http_error(code, body):
        def fake(request, timeout=0):
            raise urllib.error.HTTPError(
                request.full_url, code, "err", {}, io.BytesIO(body)
            )

        return fake

    monkeypatch.setattr(
        urllib.request, "urlopen", http_error(429, b'{"message": "slow down"}')
    )
    with pytest.raises(store.SportsError) as info:
        store.fetch_json("GET", "https://site.api.espn.com/x")
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "slow down" in str(info.value)

    monkeypatch.setattr(urllib.request, "urlopen", http_error(403, b"<html>Access Denied</html>"))
    with pytest.raises(store.SportsError) as info:
        store.fetch_json("GET", "https://site.api.espn.com/x")
    assert info.value.reason == "http_error"
    assert info.value.status == 403
    assert "Access Denied" in str(info.value)

    def network_error(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", network_error)
    with pytest.raises(store.SportsError) as info:
        store.fetch_json("GET", "https://site.api.espn.com/x")
    assert info.value.reason == "network_error"
    assert "dns failure" in str(info.value)


def test_fetch_json_size_cap_and_invalid_json(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout=0: _FakeUrlResponse(b"x" * 33)
    )
    with pytest.raises(store.SportsError) as info:
        store.fetch_json("GET", "https://site.api.espn.com/x")
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout=0: _FakeUrlResponse(b"not json")
    )
    with pytest.raises(store.SportsError) as info:
        store.fetch_json("GET", "https://site.api.espn.com/x")
    assert info.value.reason == "invalid_response"


def test_fetch_json_invalid_success_payload_type(monkeypatch):
    store = submodule("store")
    # A JSON list is valid JSON; callers still guard for dict shapes.
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout=0: _FakeUrlResponse(b"[1, 2]")
    )
    assert store.fetch_json("GET", "https://site.api.espn.com/x") == [1, 2]
