"""Chess Desk tests: manifest, normalization, tools, fetch_json, CLI and TestHost (offline)."""

from __future__ import annotations

import copy
import io
import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from chess_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
UA = "EvaChessDesk/0.1 (contact@example.invalid)"


def _services(tmp_path, **settings):
    merged = {"min_interval_seconds": 0}
    merged.update(settings)
    return FakeServices(profile_home=tmp_path, settings=merged).to_services()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class FakeFetcher:
    """Route URLs by substring; records every requested URL."""

    def __init__(self, routes):
        self.routes = list(routes)
        self.calls: list[str] = []

    def __call__(self, url, timeout=None):
        self.calls.append(url)
        for key, value in self.routes:
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return copy.deepcopy(value)
        raise AssertionError(f"unexpected URL: {url}")


class FakeResponse:
    def __init__(self, body: bytes, url: str | None = None):
        self._body = body
        self._url = url

    def read(self, n=-1):
        if n is None or n < 0:
            return self._body
        return self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def geturl(self):
        return self._url


USER_DRN = {
    "id": "drnykterstein",
    "username": "DrNykterstein",
    "perfs": {
        "ultraBullet": {"games": 92, "rating": 2406, "rd": 241, "prog": -7, "prov": True},
        "bullet": {"games": 9585, "rating": 3263, "rd": 96, "prog": 23},
        "blitz": {"games": 614, "rating": 3196, "rd": 156, "prog": 66, "prov": True},
        "rapid": {"games": 0, "rating": 2500, "rd": 150, "prog": 0, "prov": True},
        "classical": {"games": 0, "rating": 2500, "rd": 150, "prog": 0, "prov": True},
        "correspondence": {"games": 0, "rating": 1500, "rd": 500, "prog": 0, "prov": True},
        "chess960": {"games": 129, "rating": 2541, "rd": 200, "prog": -26, "prov": True},
        "atomic": {"games": 25, "rating": 2160, "rd": 267, "prog": 85, "prov": True},
    },
    "title": "GM",
    "patron": True,
    "createdAt": 1544100290814,
    "profile": {},
    "seenAt": 1798479391880,
    "url": "https://lichess.org/@/DrNykterstein",
    "count": {
        "all": 10460,
        "rated": 10445,
        "draw": 834,
        "loss": 2409,
        "win": 7217,
        "bookmark": 0,
        "playing": 0,
        "import": 0,
        "me": 0,
    },
}

USER_FULL = {
    "id": "mary",
    "username": "Mary",
    "title": "IM",
    "perfs": {
        "bullet": {"games": 24, "rating": 994, "rd": 113, "prog": -47, "prov": True},
        "blitz": {"games": 157, "rating": 1131, "rd": 45, "prog": 8},
        "puzzle": {"games": 415, "rating": 1712, "rd": 80, "prog": 5},
    },
    "profile": {"flag": "TR", "realName": "Mary Test", "location": "Mary City"},
    "createdAt": 1544100290814,
    "seenAt": 1798479391880,
    "url": "https://lichess.org/@/Mary",
    "count": {"all": 181, "rated": 181, "draw": 10, "loss": 60, "win": 111},
}

STATUS_ONLINE = [{"id": "drnykterstein", "name": "DrNykterstein", "title": "GM", "online": True}]
STATUS_OFFLINE = [{"id": "drnykterstein", "name": "DrNykterstein", "title": "GM"}]

TOP_5_BLITZ = {
    "users": [
        {"id": "yarebore", "username": "Yarebore", "perfs": {"blitz": {"rating": 2973, "progress": 14}}, "title": "GM"},
        {"id": "higuruma_j", "username": "higuruma_j", "perfs": {"blitz": {"rating": 2958, "progress": -2}}},
        {"id": "cutemouse83", "username": "cutemouse83", "perfs": {"blitz": {"rating": 2948, "progress": 15}}, "title": "GM", "online": True},
        {"id": "spitonthatthing", "username": "spitonthatthing", "perfs": {"blitz": {"rating": 2947, "progress": 11}}},
        {"id": "elconceto", "username": "elconceto", "perfs": {"blitz": {"rating": 2944, "progress": 12}}},
    ]
}

PUZZLE_DAILY = {
    "game": {
        "id": "veyDr3aQ",
        "perf": {"key": "blitz", "name": "Blitz"},
        "rated": True,
        "players": [
            {"name": "Ahedrista", "id": "ahedrista", "color": "white", "rating": 1985},
            {"name": "chess_architect300", "id": "chess_architect300", "color": "black", "rating": 1887},
        ],
        "pgn": "Nf3 d5 c4 dxc4 e3 Nc6 Bxc4 e6 O-O Nf6 b3 Be7 Bb2 O-O Qe2 a6",
        "clock": "3+2",
    },
    "puzzle": {
        "id": "7xTqf",
        "rating": 1846,
        "plays": 118156,
        "solution": ["h6g7", "g8g7", "d4f5", "g7g8"],
        "themes": [
            "middlegame",
            "discoveredCheck",
            "attraction",
            "long",
            "mateIn3",
            "sacrifice",
            "kingsideAttack",
            "doubleCheck",
        ],
        "fen": "r4rk1/1b3pbp/pq2p1pQ/1p1n4/3N4/PP2P3/RB3PPP/1B1R2K1 w - - 1 1",
        "lastMove": "f6g7",
        "initialPly": 37,
    },
}

PUZZLE_BY_ID = copy.deepcopy(PUZZLE_DAILY)
PUZZLE_BY_ID["puzzle"]["id"] = "hXNHy"
PUZZLE_BY_ID["puzzle"]["rating"] = 1728
PUZZLE_BY_ID["puzzle"]["solution"] = ["e2f2", "e3f2", "c2h7", "g8h7", "f4f8"]
PUZZLE_BY_ID["game"]["id"] = "wpKO78RW"


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["chess_status", "chess_profile", "chess_top", "chess_puzzle"])
    assert len(names) == 4
    for tool in module.plugin.tools:
        assert tool.toolset == "chess"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: chess-desk" in text
    assert "label: Chess Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/chess-desk"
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
    assert "min_interval_seconds:" in text
    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert {
        "chess",
        "chess status",
        "chess profile",
        "chess top",
        "chess puzzle",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_reports_source_and_caveats_without_network(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)

    def no_network(*args, **kwargs):
        raise AssertionError("status must not use the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "chess-desk"
    assert result["keyless"] is True
    assert "Lichess" in result["coverage"]
    assert "not FIDE" in result["coverage"] or "Not FIDE" in result["coverage"]
    assert "Glicko" in " ".join(result["caveats"])
    assert "429" in result["rate_limits"]
    assert "not official FIDE" in " ".join(result["caveats"])
    assert result["no_account_actions"] is True
    assert result["no_engine_analysis"] is True
    assert "blitz" in result["leaderboard_perfs"]
    assert "standard" not in result["leaderboard_perfs"]
    assert result["timeout_seconds"] == 20
    assert result["min_interval_seconds"] == 0.0

    # Bad settings fall back safely and never raise.
    weird = _services(
        tmp_path,
        request_timeout_seconds="oops",
        min_interval_seconds="nope",
    )
    fallback = store.status(weird)
    assert fallback["timeout_seconds"] == 20
    assert fallback["min_interval_seconds"] == 1.0


# ── profile ───────────────────────────────────────────────────────────────────


def test_profile_normalizes_live_shape(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [
            ("/api/user/DrNykterstein", USER_DRN),
            ("/api/users/status", STATUS_ONLINE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.profile(_services(tmp_path), "DrNykterstein")
    assert result["username"] == "DrNykterstein"
    assert result["title"] == "GM"
    assert "name" not in result
    assert "country" not in result
    assert result["created_at"] == "2018-12-06T12:44:50Z"
    assert result["last_seen"] == "2026-12-28T17:36:31Z"
    assert result["online"] is True
    assert result["url"] == "https://lichess.org/@/DrNykterstein"
    assert result["source"] == "lichess"
    assert result["fetched_at"] == "2027-01-02T12:00:00Z"
    assert result["perfs"]["bullet"] == {"rating": 3263, "rd": 96, "progress": 23, "games": 9585}
    assert result["perfs"]["blitz"] == {
        "rating": 3196,
        "rd": 156,
        "progress": 66,
        "games": 614,
        "provisional": True,
    }
    assert result["perfs"]["rapid"]["provisional"] is True
    assert "ultraBullet" not in result["perfs"]
    assert "chess960" not in result["perfs"]
    assert result["counts"] == {
        "games": 10460,
        "rated": 10445,
        "wins": 7217,
        "losses": 2409,
        "draws": 834,
        "playing": 0,
    }
    assert fake.calls == [
        "https://lichess.org/api/user/DrNykterstein",
        "https://lichess.org/api/users/status?ids=DrNykterstein",
    ]
    assert "notes" not in result


def test_profile_optional_fields_and_puzzle_count(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [
            ("/api/user/Mary", USER_FULL),
            ("/api/users/status", []),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.profile(_services(tmp_path), " Mary ")
    assert result["username"] == "Mary"
    assert result["name"] == "Mary Test"
    assert result["country"] == "TR"
    assert result["online"] is False  # absent from status response
    assert result["perfs"]["puzzle"] == {
        "rating": 1712,
        "rd": 80,
        "progress": 5,
        "games": 415,
    }
    assert result["counts"]["puzzle"] == 415
    assert result["counts"]["games"] == 181
    assert _query(fake.calls[1])["ids"] == ["Mary"]


def test_profile_offline_user_and_status_failure(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [
            ("/api/user/DrNykterstein", USER_DRN),
            ("/api/users/status", STATUS_OFFLINE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    offline = store.profile(_services(tmp_path), "DrNykterstein")
    assert offline["online"] is False

    limited = store.ChessError(
        "Lichess rate limit hit (HTTP 429). Wait about a minute before retrying.",
        reason="rate_limited",
        status=429,
    )
    fake2 = FakeFetcher(
        [
            ("/api/user/DrNykterstein", USER_DRN),
            ("/api/users/status", limited),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake2)
    partial = store.profile(_services(tmp_path), "DrNykterstein")
    assert partial["username"] == "DrNykterstein"
    assert "online" not in partial
    assert any("rate_limited" in note for note in partial["notes"])


@pytest.mark.parametrize(
    "username",
    ["", "a", "has space", "bad!name", "x" * 31, "semi;colon", "Åke"],
)
def test_profile_rejects_invalid_usernames(tmp_path, username):
    store = submodule("store")
    with pytest.raises(store.ChessError) as info:
        store.profile(_services(tmp_path), username)
    assert info.value.reason == "invalid_username"


# ── top ───────────────────────────────────────────────────────────────────────


def test_top_normalizes_leaderboard(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher([("/api/player/top/5/blitz", TOP_5_BLITZ)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.top(_services(tmp_path), perf=None, limit=5)
    assert fake.calls == ["https://lichess.org/api/player/top/5/blitz"]
    assert result["perf"] == "blitz"
    assert result["limit"] == 5
    assert result["count"] == 5
    assert result["players"][0] == {
        "rank": 1,
        "username": "Yarebore",
        "title": "GM",
        "rating": 2973,
        "progress": 14,
    }
    assert result["players"][1] == {
        "rank": 2,
        "username": "higuruma_j",
        "rating": 2958,
        "progress": -2,
    }
    assert result["players"][2]["online"] is True
    assert result["players"][2]["rank"] == 3
    assert "country" not in result["players"][0]
    assert result["fetched_at"] == "2027-01-02T12:00:00Z"
    assert "country" in result["note"]


def test_top_canonicalizes_perf_and_caps_rows(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                "/api/player/top/3/ultraBullet",
                {
                    "users": [
                        {"username": "A", "perfs": {"ultraBullet": {"rating": 2500, "progress": 1}}},
                        {"username": "B", "perfs": {"ultraBullet": {"rating": 2499, "progress": -1}}},
                        {"username": "C", "perfs": {"ultraBullet": {"rating": 2498, "progress": 0}}},
                        {"username": "D", "perfs": {"ultraBullet": {"rating": 2497, "progress": 0}}},
                    ]
                },
            ),
            (
                "/api/player/top/1/kingOfTheHill",
                {"users": [{"username": "K", "perfs": {"kingOfTheHill": {"rating": 2400, "progress": 3}}}]},
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.top(_services(tmp_path), perf="ultrabullet", limit=3)
    assert result["perf"] == "ultraBullet"
    assert result["count"] == 3
    assert [row["username"] for row in result["players"]] == ["A", "B", "C"]
    assert fake.calls == ["https://lichess.org/api/player/top/3/ultraBullet"]

    result2 = store.top(_services(tmp_path), perf="kingofthehill", limit=1)
    assert result2["perf"] == "kingOfTheHill"
    assert result2["players"][0]["rating"] == 2400
    assert fake.calls[-1].endswith("/api/player/top/1/kingOfTheHill")


def test_top_validates_perf_and_limit(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network")))

    for perf in ("standard", "correspondence", "puzzle", "bogus"):
        with pytest.raises(store.ChessError) as info:
            store.top(_services(tmp_path), perf=perf, limit=5)
        assert info.value.reason == "invalid_perf"
    with pytest.raises(store.ChessError) as info:
        store.top(_services(tmp_path), perf="standard", limit=5)
    assert "classical" in str(info.value)

    for limit in (0, 21, -1, True):
        with pytest.raises(store.ChessError) as info:
            store.top(_services(tmp_path), perf="blitz", limit=limit)
        assert info.value.reason == "invalid_limit"


def test_top_rejects_malformed_envelope(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: {"unexpected": True})
    with pytest.raises(store.ChessError) as info:
        store.top(_services(tmp_path), perf="blitz", limit=5)
    assert info.value.reason == "invalid_response"


# ── puzzle ────────────────────────────────────────────────────────────────────


def test_puzzle_daily_normalized(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher([("/api/puzzle/daily", PUZZLE_DAILY)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.puzzle(_services(tmp_path))
    assert fake.calls == ["https://lichess.org/api/puzzle/daily"]
    assert result["source"] == "daily"
    assert result["id"] == "7xTqf"
    assert result["rating"] == 1846
    assert result["plays"] == 118156
    assert result["themes"] == [
        "middlegame",
        "discoveredCheck",
        "attraction",
        "long",
        "mateIn3",
        "sacrifice",
        "kingsideAttack",
        "doubleCheck",
    ]
    assert result["initial_fen"] == PUZZLE_DAILY["puzzle"]["fen"]
    assert result["initial_ply"] == 37
    assert result["last_move"] == "f6g7"
    assert result["solution"] == ["h6g7", "g8g7", "d4f5", "g7g8"]
    assert result["moves"] == result["solution"]
    assert result["solution_first"] == "h6g7"
    assert result["solution_length"] == 4
    assert result["url"] == "https://lichess.org/training/7xTqf"
    assert result["game_url"] == "https://lichess.org/veyDr3aQ"
    assert result["game"]["id"] == "veyDr3aQ"
    assert result["game"]["perf"] == "blitz"
    assert result["game"]["perf_name"] == "Blitz"
    assert result["game"]["rated"] is True
    assert result["game"]["clock"] == "3+2"
    assert result["game"]["players"][0] == {
        "name": "Ahedrista",
        "id": "ahedrista",
        "rating": 1985,
        "color": "white",
    }
    assert result["game"]["pgn"].startswith("Nf3 d5 c4")
    assert result["fetched_at"] == "2027-01-02T12:00:00Z"
    assert "spoiler" in result["spoiler_note"]


def test_puzzle_by_id_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/api/puzzle/hXNHy", PUZZLE_BY_ID)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.puzzle(_services(tmp_path), "hXNHy")
    assert fake.calls == ["https://lichess.org/api/puzzle/hXNHy"]
    assert result["source"] == "id"
    assert result["id"] == "hXNHy"
    assert result["rating"] == 1728
    assert result["solution_length"] == 5
    assert result["solution_first"] == "e2f2"
    assert result["url"] == "https://lichess.org/training/hXNHy"
    assert result["game_url"] == "https://lichess.org/wpKO78RW"

    for bad in ("a b", "bad/id", "x", "x" * 33, "../etc"):
        with pytest.raises(store.ChessError) as info:
            store.puzzle(_services(tmp_path), bad)
        assert info.value.reason == "invalid_puzzle_id"


def test_puzzle_malformed_and_not_found(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: {"game": {}})
    with pytest.raises(store.ChessError) as info:
        store.puzzle(_services(tmp_path))
    assert info.value.reason == "invalid_response"

    missing = store.ChessError(
        "Lichess request failed (HTTP 404): Lichess returned an HTML page instead of JSON",
        reason="not_found",
        status=404,
    )
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: (_ for _ in ()).throw(missing))
    tools = submodule("tools")
    result = tools.handle_puzzle(_services(tmp_path), tools.PuzzleParams(id="zzzzzzzzzz"))
    assert isinstance(result, ToolError)
    assert result.details == {"reason": "not_found", "status": 404}


# ── fetch_json ────────────────────────────────────────────────────────────────


def test_fetch_json_sends_user_agent_and_accept(monkeypatch):
    store = submodule("store")
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        seen["method"] = request.get_method()
        seen["timeout"] = timeout
        return FakeResponse(b'{"ok": true}')

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    data = store.fetch_json("https://lichess.org/api/user/DrNykterstein", timeout=12.0)
    assert data == {"ok": True}
    assert seen["url"] == "https://lichess.org/api/user/DrNykterstein"
    assert seen["headers"]["User-agent"] == UA
    assert seen["headers"]["Accept"] == "application/json"
    assert seen["method"] == "GET"
    assert seen["timeout"] == 12.0


@pytest.mark.parametrize(
    "url",
    [
        "http://lichess.org/api/user/x",
        "https://evil.example/api/user/x",
        "https://user:pass@lichess.org/api/user/x",
        "https://lichess.org/not-api/user/x",
        "https://lichess.org/",
        "",
    ],
)
def test_fetch_json_rejects_bad_urls(url):
    store = submodule("store")
    with pytest.raises(store.ChessError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_url"


def test_fetch_json_maps_http_network_size_and_json_errors(monkeypatch):
    store = submodule("store")
    url = "https://lichess.org/api/user/DrNykterstein"

    def raising(exc):
        def fake_urlopen(request, timeout=None):
            raise exc
        return fake_urlopen

    cases = [
        (
            urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b'{"error":"Not found"}')),
            "not_found",
            404,
            "Not found",
        ),
        (
            urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b"slow down")),
            "rate_limited",
            429,
            "Wait about a minute",
        ),
        (
            urllib.error.HTTPError(url, 500, "Server Error", {}, io.BytesIO(b"")),
            "http_error",
            500,
            "HTTP 500",
        ),
        (
            urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"bad"}')),
            "bad_request",
            400,
            "bad",
        ),
    ]
    for exc, reason, status, fragment in cases:
        monkeypatch.setattr(store.urllib.request, "urlopen", raising(exc))
        with pytest.raises(store.ChessError) as info:
            store.fetch_json(url)
        assert info.value.reason == reason
        assert info.value.status == status
        assert fragment in str(info.value)

    html_exc = urllib.error.HTTPError(
        "https://lichess.org/api/puzzle/zzzzzzzzzz",
        404,
        "Not Found",
        {},
        io.BytesIO(b"<!DOCTYPE html><html></html>"),
    )
    monkeypatch.setattr(store.urllib.request, "urlopen", raising(html_exc))
    with pytest.raises(store.ChessError) as info:
        store.fetch_json("https://lichess.org/api/puzzle/zzzzzzzzzz")
    assert info.value.reason == "not_found"
    assert "HTML page" in str(info.value)

    monkeypatch.setattr(
        store.urllib.request, "urlopen", raising(urllib.error.URLError("dns failure"))
    )
    with pytest.raises(store.ChessError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request, "urlopen", raising(TimeoutError("timed out"))
    )
    with pytest.raises(store.ChessError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store.ChessError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"not json"),
    )
    with pytest.raises(store.ChessError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


def test_pacing_uses_min_interval(tmp_path, monkeypatch):
    store = submodule("store")
    calls = []
    monkeypatch.setattr(store, "fetch_json", lambda url, timeout=None: calls.append(url) or {})
    clock = {"now": 100.0}
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(round(seconds, 3))
        clock["now"] += seconds

    monkeypatch.setattr(store.time, "sleep", fake_sleep)
    monkeypatch.setattr(store.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(store, "_LAST_REQUEST", 0.0)
    services = _services(tmp_path, min_interval_seconds=1.0)
    store._get_json(services, "https://lichess.org/api/a")
    assert sleeps == []  # first request only starts the clock
    clock["now"] = 100.4
    store._get_json(services, "https://lichess.org/api/b")
    assert sleeps == [0.6]
    assert clock["now"] == pytest.approx(101.0)
    store._get_json(services, "https://lichess.org/api/c")
    assert sleeps == [0.6, 1.0]
    assert len(calls) == 3

    # interval 0 disables pacing entirely
    sleep_count = len(sleeps)
    zero = _services(tmp_path, min_interval_seconds=0)
    store._get_json(zero, "https://lichess.org/api/d")
    store._get_json(zero, "https://lichess.org/api/e")
    assert len(sleeps) == sleep_count


# ── handlers and TestHost ─────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_profile(services, tools.ProfileParams(username="DrNykterstein")),
        tools.handle_top(services, tools.TopParams(perf="blitz", limit=5)),
        tools.handle_puzzle(services, tools.PuzzleParams()),
        tools.handle_puzzle(services, tools.PuzzleParams(id="7xTqf")),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    bad_profile = tools.handle_profile(services, tools.ProfileParams(username="x"))
    assert isinstance(bad_profile, ToolError)
    assert bad_profile.details["reason"] == "invalid_username"

    bad_top = tools.handle_top(services, tools.TopParams(perf="standard", limit=5))
    assert isinstance(bad_top, ToolError)
    assert bad_top.details["reason"] == "invalid_perf"

    bad_limit = tools.handle_top(services, tools.TopParams(perf="blitz", limit=99))
    assert isinstance(bad_limit, ToolError)
    assert bad_limit.details["reason"] == "invalid_limit"

    bad_puzzle = tools.handle_puzzle(services, tools.PuzzleParams(id="bad id!"))
    assert isinstance(bad_puzzle, ToolError)
    assert bad_puzzle.details["reason"] == "invalid_puzzle_id"

    status_result = tools.handle_status(_services(tmp_path, request_timeout_seconds="oops"))
    assert status_result["ok"] is True


def _fake_for(store):
    return FakeFetcher(
        [
            ("/api/user/DrNykterstein", USER_DRN),
            ("/api/users/status?ids=DrNykterstein", STATUS_ONLINE),
            ("/api/player/top/5/blitz", TOP_5_BLITZ),
            ("/api/player/top/10/blitz", TOP_5_BLITZ),
            ("/api/player/top/3/blitz", TOP_5_BLITZ),
            ("/api/puzzle/daily", PUZZLE_DAILY),
            ("/api/puzzle/hXNHy", PUZZLE_BY_ID),
        ]
    )


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = _fake_for(store)
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={"min_interval_seconds": 0})

    with TestHost(module.plugin, services=services, plugin_id="chess-desk") as host:
        status = host.call_tool("chess_status", {})
        assert status["plugin"] == "chess-desk"
        assert status["verified_on"] == "2027-01-02"

        prof = host.call_tool("chess_profile", {"username": "DrNykterstein"})
        assert prof["title"] == "GM"
        assert prof["online"] is True
        assert prof["perfs"]["bullet"]["rating"] == 3263

        top = host.call_tool("chess_top", {"perf": "blitz", "limit": 5})
        assert top["count"] == 5
        assert top["players"][0]["username"] == "Yarebore"

        default_top = host.call_tool("chess_top", {})
        assert default_top["perf"] == "blitz"
        assert default_top["limit"] == 10

        daily = host.call_tool("chess_puzzle", {})
        assert daily["id"] == "7xTqf"
        assert daily["solution_first"] == "h6g7"

        by_id = host.call_tool("chess_puzzle", {"id": "hXNHy"})
        assert by_id["id"] == "hXNHy"
        assert by_id["source"] == "id"

        with pytest.raises(ArgumentError):
            host.call_tool("chess_profile", {})
        with pytest.raises(ArgumentError):
            host.call_tool("chess_top", {"bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("chess_top", {"limit": "ten"})
        with pytest.raises(ArgumentError):
            host.call_tool("chess_profile", {"username": "DrNykterstein", "extra": 1})


def test_cli_commands_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    cli = submodule("cli")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = _fake_for(store)
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={"min_interval_seconds": 0})

    with TestHost(module.plugin, services=services, plugin_id="chess-desk") as host:
        root = host.run_command("chess")
        assert root.status == 0
        assert "Usage: eva chess" in root.text

        status = host.run_command("chess status", ["--json"])
        assert status.status == 0
        assert json.loads(status.text)["plugin"] == "chess-desk"
        human = host.run_command("chess status")
        assert "Chess desk: Lichess only" in human.text

        prof_json = host.run_command("chess profile", ["DrNykterstein", "--json"])
        assert prof_json.status == 0
        assert json.loads(prof_json.text)["username"] == "DrNykterstein"
        prof_human = host.run_command("chess profile", ["DrNykterstein"])
        assert "GM DrNykterstein" in prof_human.text
        assert "bullet=3263" in prof_human.text
        assert "wins=7217" in prof_human.text

        top_json = host.run_command("chess top", ["--perf", "blitz", "--limit", "5", "--json"])
        assert top_json.status == 0
        assert len(json.loads(top_json.text)["players"]) == 5
        top_human = host.run_command("chess top", ["--perf", "blitz", "--limit", "5"])
        assert "Lichess top 5 blitz" in top_human.text
        assert "1. GM Yarebore — 2973" in top_human.text

        puzzle_json = host.run_command("chess puzzle", ["--json"])
        assert puzzle_json.status == 0
        assert json.loads(puzzle_json.text)["id"] == "7xTqf"
        puzzle_human = host.run_command("chess puzzle", ["hXNHy"])
        assert "Lichess puzzle hXNHy" in puzzle_human.text
        assert "https://lichess.org/training/hXNHy" in puzzle_human.text

        bad_perf = host.run_command("chess top", ["--perf", "standard"])
        assert bad_perf.status == 1
        assert bad_perf.text.startswith("✗ ")
        assert "classical" in bad_perf.text

        bad_user = host.run_command("chess profile", ["x"])
        assert bad_user.status == 1
        assert bad_user.text.startswith("✗ ")

        bad_puzzle = host.run_command("chess puzzle", ["bad id!"])
        assert bad_puzzle.status == 1
        assert bad_puzzle.text.startswith("✗ ")

        # Unexpected errors in the CLI boundary are caught and reported.
        monkeypatch.setattr(cli, "top", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        boom = host.run_command("chess top")
        assert boom.status == 1
        assert boom.text.startswith("✗ unexpected top error")
        assert "RuntimeError" in boom.text
