"""Game Desk: manifest, status, Steam data, Epic freebies and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from game_desk_fixtures import (
    ENV_SECRET,
    EPIC_PAYLOAD,
    NOW,
    SECRET,
    STEAM_DETAIL_FREE_PAYLOAD,
    STEAM_DETAIL_NOPRICE_PAYLOAD,
    STEAM_DETAIL_NOT_FOUND_PAYLOAD,
    STEAM_DETAIL_PAID_PAYLOAD,
    STEAM_FEATURED_PAYLOAD,
    STEAM_NEWS_EMPTY_PAYLOAD,
    STEAM_NEWS_PAYLOAD,
    STEAM_PLAYERS_NONE_PAYLOAD,
    STEAM_PLAYERS_PAYLOAD,
    STEAM_SEARCH_PAYLOAD,
    FakeResponse,
    _cli_handler,
    _fetcher,
    _services,
)
from game_desk_test_support import ROOT, load_package, submodule


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _store(tmp_path, routes, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.GameDeskStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW
    )
    return store, calls


def test_manifest_tools_cli_and_files():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "game_detail",
        "game_freebies",
        "game_news",
        "game_players",
        "game_search",
        "game_status",
    ]
    assert module.TOOLSET == "game-desk"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: game-desk" in text
    assert "label: Game Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in ("steam_api_key", "region", "request_timeout_seconds"):
        assert f"  {key}:" in text
    assert "env: STEAM_API_KEY" in text
    assert "name: STEAM_API_KEY" in text
    assert "type: secret" in text
    assert "final checkout" in text and "unofficial" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "game",
        "game detail",
        "game freebies",
        "game news",
        "game players",
        "game search",
        "game status",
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
    assert (ROOT / "tests" / "game_desk_test_support.py").is_file()


def test_status_sources_region_limits_and_notes(tmp_path):
    store_mod = submodule("store")
    result = store_mod.GameDeskStore(_services(tmp_path)).status()

    assert result["ok"] is True
    assert result["plugin"] == "game-desk"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "game-desk"
    assert result["region"] == "CA"
    assert result["currency"] == "CAD"
    assert result["steam_key_configured"] is False
    assert result["steam_key_source"] == "none"
    assert result["sources"]["steam_store"]["verified"] is True
    assert result["sources"]["steam_store"]["keyless"] is True
    assert result["sources"]["steam_store"]["region"] == "CA"
    assert result["sources"]["steam_store"]["currency"] == "CAD"
    assert result["sources"]["steam_web_api"]["verified"] is True
    assert result["sources"]["epic_freebies"]["verified"] is True
    assert result["sources"]["epic_freebies"]["unofficial"] is True
    assert result["endpoints"]["steam_search"].startswith(
        "https://store.steampowered.com/api/storesearch/"
    )
    assert "appids={appid}" in result["endpoints"]["steam_detail"]
    assert result["endpoints"]["steam_news"].startswith(
        "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
    )
    assert result["endpoints"]["steam_players"].startswith(
        "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/"
    )
    assert result["endpoints"]["epic_freebies"].startswith(
        "https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions?"
    )
    assert result["limits"]["default_region"] == "CA"
    assert result["limits"]["currency_by_region"] == {"CA": "CAD", "US": "USD"}
    assert result["limits"]["news_limit_default"] == 5
    assert result["limits"]["news_limit_max"] == 10
    assert result["settings"]["region"] == "CA"
    assert result["settings"]["request_timeout_seconds"] == 15
    notes = " ".join(result["notes"])
    assert "final checkout price is authoritative" in notes
    assert "may lag" in notes
    assert "unofficial, undocumented" in notes
    assert "2027-01-02" in notes
    assert "keyless" in notes
    assert "steam_api_key" in notes and "redacted" in notes


def test_status_key_sources_precedence_and_no_secret_leak(tmp_path, monkeypatch):
    store_mod = submodule("store")

    from_settings = store_mod.GameDeskStore(
        _services(tmp_path, steam_api_key=SECRET)
    ).status()
    assert from_settings["steam_key_configured"] is True
    assert from_settings["steam_key_source"] == "settings"
    assert SECRET not in json.dumps(from_settings)

    monkeypatch.setenv("STEAM_API_KEY", ENV_SECRET)
    from_env = store_mod.GameDeskStore(_services(tmp_path)).status()
    assert from_env["steam_key_configured"] is True
    assert from_env["steam_key_source"] == "env"
    assert ENV_SECRET not in json.dumps(from_env)

    both = store_mod.GameDeskStore(
        _services(tmp_path, steam_api_key=SECRET)
    ).status()
    assert both["steam_key_source"] == "settings"
    dumped = json.dumps(both)
    assert SECRET not in dumped and ENV_SECRET not in dumped

    blank = store_mod.GameDeskStore(
        _services(tmp_path, steam_api_key="   ")
    ).status()
    assert blank["steam_key_source"] == "env"


def test_status_timeout_and_region_settings(tmp_path):
    store_mod = submodule("store")
    cases = [(30, 30), (999, 120), (0, 1), (-5, 1), ("x", 15), (True, 15), (15.5, 15)]
    for raw, expected in cases:
        result = store_mod.GameDeskStore(
            _services(tmp_path, request_timeout_seconds=raw)
        ).status()
        assert result["timeout_seconds"] == expected

    us = store_mod.GameDeskStore(_services(tmp_path, region="us")).status()
    assert us["region"] == "US" and us["currency"] == "USD"
    bad = store_mod.GameDeskStore(_services(tmp_path, region="FR")).status()
    assert bad["region"] == "CA" and bad["currency"] == "CAD"


def test_search_normalizes_cents_skips_junk_and_notes_null_prices(tmp_path):
    store, calls = _store(tmp_path, [("/storesearch/", STEAM_SEARCH_PAYLOAD)])
    result = store.search(query="portal")

    assert len(calls) == 1
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "store.steampowered.com"
    assert parsed.path == "/api/storesearch/"
    assert _query(calls[0]["url"]) == {
        "term": ["portal"],
        "cc": ["CA"],
        "l": ["en"],
    }
    assert result["ok"] is True and result["source"] == "steam"
    assert result["region"] == "CA" and result["currency"] == "CAD"
    assert result["count"] == 2
    assert result["returned_by_api"] == 6
    assert result["skipped"] == 4
    assert result["total"] == 12
    assert result["unpriced"] == 1
    first, second = result["results"]
    assert first == {
        "appid": 620,
        "name": "Portal 2",
        "price": 2.49,
        "currency": "CAD",
        "platforms": ["windows", "linux"],
        "image_url": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/tiny.jpg",
    }
    assert second["appid"] == 570 and second["name"] == "Dota 2"
    assert second["price"] is None and second["currency"] is None
    assert second["platforms"] == ["windows", "mac", "linux"]
    assert "final checkout price is authoritative" in result["note"]
    assert "no listed price" in result["note"]

    # US region passes cc=US and reports USD.
    store_us, calls_us = _store(
        tmp_path, [("/storesearch/", STEAM_SEARCH_PAYLOAD)], region="CA"
    )
    us_result = store_us.search(query="portal", cc="US")
    assert _query(calls_us[0]["url"])["cc"] == ["US"]
    assert us_result["region"] == "US" and us_result["currency"] == "USD"

    # Region setting supplies the default when cc is omitted.
    store_ca, calls_ca = _store(
        tmp_path, [("/storesearch/", STEAM_SEARCH_PAYLOAD)], region="US"
    )
    default_result = store_ca.search(query="portal")
    assert _query(calls_ca[0]["url"])["cc"] == ["US"]
    assert default_result["region"] == "US"


def test_search_validation_and_handler_errors(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, calls = _store(tmp_path, [])
    for kwargs in (
        {},
        {"query": "   "},
        {"query": 123},
        {"query": "x" * 101},
        {"query": "portal", "cc": "FR"},
        {"query": "portal", "cc": 1},
        {"query": "por\x00tal"},
    ):
        with pytest.raises(store_mod.GameDeskError) as info:
            store.search(**kwargs)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    services = _services(tmp_path)
    bad = tools_mod.search(
        services, tools_mod.SearchParams.model_construct(query="   ")
    )
    assert isinstance(bad, ToolError)
    assert bad.details["reason"] == "invalid_arguments"
    bad_cc = tools_mod.search(
        services, tools_mod.SearchParams.model_construct(query="portal", cc="FR")
    )
    assert isinstance(bad_cc, ToolError)
    assert bad_cc.details["reason"] == "invalid_arguments"


def test_detail_normalizes_paid_free_and_region_locked(tmp_path):
    store, calls = _store(
        tmp_path,
        [
            ("appids=620", STEAM_DETAIL_PAID_PAYLOAD),
            ("appids=570", STEAM_DETAIL_FREE_PAYLOAD),
            ("appids=999&", STEAM_DETAIL_NOPRICE_PAYLOAD),
        ],
    )
    paid = store.detail(appid=620)
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.path == "/api/appdetails"
    assert _query(calls[0]["url"]) == {
        "appids": ["620"],
        "cc": ["CA"],
        "l": ["en"],
    }
    result = paid["result"]
    assert result["appid"] == 620
    assert result["name"] == "Portal 2"
    assert result["type"] == "game"
    assert result["short_description"] == 'The "Perpetual Testing Initiative" expanded.'
    assert result["developers"] == ["Valve"] and result["publishers"] == ["Valve"]
    assert result["release_date"] == "18 Apr, 2011" and result["coming_soon"] is False
    assert result["price"] == 2.49 and result["currency"] == "CAD"
    assert result["original_price"] == 12.49
    assert result["discount_percent"] == 80
    assert result["is_free"] is False
    assert result["genres"] == ["Action", "Adventure"]
    assert result["categories"] == ["Single-player", "Multi-player", "Co-op"]
    assert result["metacritic"] == {
        "score": 95,
        "url": "https://www.metacritic.com/game/pc/portal-2",
    }
    assert result["platforms"] == ["windows", "linux"]
    assert result["url"] == "https://store.steampowered.com/app/620/"
    assert result["header_image"].endswith("/620/header.jpg")
    assert paid["region"] == "CA" and paid["currency"] == "CAD"

    free = store.detail(appid="570")
    assert free["result"]["is_free"] is True
    assert free["result"]["price"] is None
    assert free["result"]["currency"] is None
    assert "free-to-play" in free["note"]

    noprice = store.detail(appid=999)
    assert noprice["result"]["price"] is None
    assert noprice["result"]["developers"] is None
    assert noprice["result"]["genres"] == []
    assert "No price is listed" in noprice["note"]


def test_detail_not_found_and_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, _ = _store(tmp_path, [("appids=999999999", STEAM_DETAIL_NOT_FOUND_PAYLOAD)])
    with pytest.raises(store_mod.GameDeskError) as info:
        store.detail(appid=999999999)
    assert info.value.reason == "not_found"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(STEAM_DETAIL_NOT_FOUND_PAYLOAD),
    )
    result = tools_mod.detail(
        _services(tmp_path), tools_mod.DetailParams(appid=999999999)
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "not_found"

    bad_store, calls = _store(tmp_path, [])
    for value in (0, -1, "abc", "620x", True, None, 1.5, 2_147_483_648, "1" * 12):
        with pytest.raises(store_mod.GameDeskError) as info:
            bad_store.detail(appid=value)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    bad_tool = tools_mod.detail(
        _services(tmp_path), tools_mod.DetailParams.model_construct(appid="abc")
    )
    assert isinstance(bad_tool, ToolError)
    assert bad_tool.details["reason"] == "invalid_arguments"

    # Unexpected upstream shapes / success=false / missing title.
    fetch_bad = _store(
        tmp_path, [("appids=620", {"620": {"success": True, "data": {"type": "game"}}})]
    )[0]
    with pytest.raises(store_mod.GameDeskError) as info:
        fetch_bad.detail(appid=620)
    assert info.value.reason == "bad_upstream_response"


def test_freebies_combines_epic_freebies_and_steam_specials(tmp_path):
    store, calls = _store(
        tmp_path,
        [
            ("/featuredcategories", STEAM_FEATURED_PAYLOAD),
            ("freeGamesPromotions", EPIC_PAYLOAD),
        ],
    )
    result = store.freebies()
    urls = {c["url"].split("?")[0]: c["url"] for c in calls}
    epic_url = urls["https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions"]
    assert _query(epic_url) == {
        "locale": ["en-US"],
        "country": ["CA"],
        "allowCountries": ["CA"],
    }
    steam_url = urls["https://store.steampowered.com/api/featuredcategories"]
    assert _query(steam_url) == {"cc": ["CA"], "l": ["en"]}

    assert result["ok"] is True
    assert result["region"] == "CA" and result["currency"] == "CAD"
    assert result["counts"] == {"epic_freebies": 1, "steam_specials": 2}
    assert result["count"] == 3
    assert result["sources"]["epic"]["ok"] is True
    assert result["sources"]["epic"]["unofficial"] is True
    assert result["sources"]["epic"]["upcoming_count"] == 1
    assert result["sources"]["steam"]["ok"] is True
    assert result["sources"]["steam"]["skipped"] == 2

    epic, steam_a, steam_b = result["results"]
    assert epic == {
        "source": "epic",
        "title": "Control Ultimate Edition",
        "deal": "free",
        "original_price": 59.99,
        "final_price": 0.0,
        "discount_percent": 100,
        "ends": "2027-01-20T16:00:00Z",
        "url": "https://store.epicgames.com/en-US/p/control-ultimate-edition",
        "currency": "CAD",
    }
    assert steam_a["source"] == "steam"
    assert steam_a["appid"] == 1086940
    assert steam_a["title"] == "Baldur's Gate 3"
    assert steam_a["deal"] == "35% off"
    assert steam_a["original_price"] == 79.99
    assert steam_a["final_price"] == 51.99
    assert steam_a["discount_percent"] == 35
    assert steam_a["ends"] == "2027-01-04T18:00:00Z"
    assert steam_a["url"] == "https://store.steampowered.com/app/1086940/"
    assert steam_b["appid"] == 730 and steam_b["deal"] == "50% off"
    assert "unofficial" in result["note"] and "final checkout" in result["note"]


def test_freebies_degrades_when_epic_unavailable(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, _ = _store(
        tmp_path,
        [
            ("freeGamesPromotions", store_mod.GameDeskError(
                "Epic: HTTP 403 (blocked or unavailable)", reason="http", status=403
            )),
            ("/featuredcategories", STEAM_FEATURED_PAYLOAD),
        ],
    )
    result = store.freebies()
    assert result["ok"] is True
    assert result["sources"]["epic"]["ok"] is False
    assert result["sources"]["epic"]["reason"] == "http"
    assert result["sources"]["steam"]["ok"] is True
    assert result["counts"] == {"epic_freebies": 0, "steam_specials": 2}
    assert all(item["source"] == "steam" for item in result["results"])
    assert "Epic free-games endpoint was unavailable" in result["note"]

    # Both sources failing returns ToolError through the handler (offline: every
    # urlopen raises).
    def all_fail(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", all_fail)
    out = tools_mod.freebies(_services(tmp_path), tools_mod.FreebiesParams())
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "network"

    both, _ = _store(
        tmp_path,
        [
            ("freeGamesPromotions", {"bad": "shape"}),
            ("/featuredcategories", {"specials": {}}),
        ],
    )
    with pytest.raises(store_mod.GameDeskError):
        both.freebies()


def test_freebies_region_arg_and_validation(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(
        tmp_path,
        [
            ("freeGamesPromotions", EPIC_PAYLOAD),
            ("/featuredcategories", STEAM_FEATURED_PAYLOAD),
        ],
    )
    result = store.freebies(cc="US")
    assert result["region"] == "US" and result["currency"] == "USD"
    for call in calls:
        assert _query(call["url"])["country" if "freeGames" in call["url"] else "cc"] == ["US"]

    for bad in ("FR", 1):
        with pytest.raises(store_mod.GameDeskError) as info:
            store.freebies(cc=bad)
        assert info.value.reason == "invalid_arguments"


def test_news_normalization_html_strip_and_limit(tmp_path):
    store, calls = _store(tmp_path, [("/ISteamNews/GetNewsForApp/v2/", STEAM_NEWS_PAYLOAD)])
    result = store.news(appid=620, limit=5)
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.netloc == "api.steampowered.com"
    assert parsed.path == "/ISteamNews/GetNewsForApp/v2/"
    assert _query(calls[0]["url"]) == {
        "appid": ["620"],
        "count": ["5"],
        "maxlength": ["300"],
        "format": ["json"],
    }
    assert result["ok"] is True and result["source"] == "steam"
    assert result["appid"] == 620 and result["limit"] == 5
    assert result["count"] == 1
    assert result["returned_by_api"] == 3
    assert result["skipped"] == 2
    assert result["total_news"] == 803
    item = result["results"][0]
    assert item["title"] == "Portal 2 matchmaking update"
    assert item["date"] == "2026-12-08T18:37:04Z"
    assert item["url"].startswith("https://steamstore-a.akamaihd.net/")
    assert "<" not in item["contents_short"] and "&quot;" not in item["contents_short"]
    assert '"Find a Friend" matchmaking' in item["contents_short"]

    # Limit is clamped by strict validation and passed as count.
    store2, calls2 = _store(tmp_path, [("/ISteamNews/GetNewsForApp/v2/", STEAM_NEWS_PAYLOAD)])
    store2.news(appid="620", limit="10")
    assert _query(calls2[0]["url"])["count"] == ["10"]

    for bad in (0, 11, -1, "x", True, 2.5):
        with pytest.raises(submodule("store").GameDeskError) as info:
            store2.news(appid=620, limit=bad)
        assert info.value.reason == "invalid_arguments"


def test_news_empty_payload_and_tool_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, _ = _store(tmp_path, [("appid=999999999", STEAM_NEWS_EMPTY_PAYLOAD)])
    with pytest.raises(store_mod.GameDeskError) as info:
        store.news(appid=999999999)
    assert info.value.reason == "not_found"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(STEAM_NEWS_EMPTY_PAYLOAD),
    )
    out = tools_mod.news(
        _services(tmp_path), tools_mod.NewsParams(appid=999999999)
    )
    assert isinstance(out, ToolError) and out.details["reason"] == "not_found"

    bad = tools_mod.news(
        _services(tmp_path), tools_mod.NewsParams.model_construct(appid=620, limit=99)
    )
    assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_arguments"


def test_players_success_missing_and_tool_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, calls = _store(tmp_path, [("appid=620", STEAM_PLAYERS_PAYLOAD)])
    result = store.players(appid=620)
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.netloc == "api.steampowered.com"
    assert parsed.path == "/ISteamUserStats/GetNumberOfCurrentPlayers/v1/"
    assert _query(calls[0]["url"]) == {"appid": ["620"], "format": ["json"]}
    assert result["ok"] is True
    assert result["appid"] == 620
    assert result["current_players"] == 4028
    assert result["player_count"] == 4028

    none_store, _ = _store(tmp_path, [("appid=999999999", STEAM_PLAYERS_NONE_PAYLOAD)])
    with pytest.raises(store_mod.GameDeskError) as info:
        none_store.players(appid=999999999)
    assert info.value.reason == "not_found"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(STEAM_PLAYERS_NONE_PAYLOAD),
    )
    out = tools_mod.players(
        _services(tmp_path), tools_mod.PlayersParams(appid=999999999)
    )
    assert isinstance(out, ToolError) and out.details["reason"] == "not_found"

    malformed, _ = _store(tmp_path, [("appid=620", {"unexpected": True})])
    with pytest.raises(store_mod.GameDeskError) as info:
        malformed.players(appid=620)
    assert info.value.reason == "bad_upstream_response"


def test_fetch_transport_errors_timeout_and_key_redaction(tmp_path, monkeypatch):
    store_mod = submodule("store")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append({"url": request.full_url, "timeout": timeout, "headers": dict(request.headers)})
        return FakeResponse(STEAM_DETAIL_PAID_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.GameDeskStore(
        _services(tmp_path, request_timeout_seconds=9, steam_api_key=SECRET),
        clock=lambda: NOW,
    )
    detail = store.detail(appid=620)
    assert detail["result"]["name"] == "Portal 2"
    assert seen[0]["timeout"] == 9.0
    headers = {k.lower(): v for k, v in seen[0]["headers"].items()}
    assert "EvaGameDesk" in headers["user-agent"]
    assert SECRET not in seen[0]["url"]

    # Injected fetcher error containing the key is redacted.
    def leaky_fetch(url, headers):
        raise store_mod.GameDeskError(
            f"upstream failed at {url}&key={SECRET}", reason="http", status=500
        )

    leaky = store_mod.GameDeskStore(
        _services(tmp_path, steam_api_key=SECRET), fetcher=leaky_fetch
    )
    with pytest.raises(store_mod.GameDeskError) as info:
        leaky.players(appid=620)
    assert SECRET not in str(info.value)
    assert "[redacted]" in str(info.value)
    assert store_mod.redact(f"x?key={SECRET}&a=1", SECRET) == "x?key=[redacted]&a=1"

    # HTTP error mapping.
    def http_error(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    err_store = store_mod.GameDeskStore(_services(tmp_path))
    with pytest.raises(store_mod.GameDeskError) as info:
        err_store.search(query="portal")
    assert (info.value.reason, info.value.status) == ("http", 429)
    assert "HTTP 429" in str(info.value)

    # Network error mapping.
    def url_error(request, timeout=None):
        raise urllib.error.URLError("dns")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.GameDeskError) as info:
        err_store.players(appid=620)
    assert info.value.reason == "network"

    # Invalid JSON.
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen", lambda request, timeout=None: FakeResponse(b"not json")
    )
    with pytest.raises(store_mod.GameDeskError) as info:
        err_store.players(appid=620)
    assert info.value.reason == "bad_upstream_response"

    # Oversized bodies are rejected.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store_mod.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store_mod.GameDeskError) as info:
        err_store.players(appid=620)
    assert info.value.reason == "too_large"

    # Refuses non-allowlisted URLs.
    with pytest.raises(store_mod.GameDeskError) as info:
        err_store._fetch_json("test", "https://evil.example/api/x", provider="steam_store")
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.GameDeskError) as info:
        err_store._fetch_json("test", "http://store.steampowered.com/api/x", provider="steam_store")
    assert info.value.reason == "invalid_arguments"


def test_cli_registration_help_and_error_paths(tmp_path):
    module = load_package()
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="game-desk", services=services)

    root = _cli_handler(module, "game")(ctx, {})
    assert root.status == 0
    for command in (
        "eva game status",
        "eva game search",
        "eva game detail",
        "eva game freebies",
        "eva game news",
        "eva game players",
    ):
        assert command in root.text
    assert "unofficial" in root.text

    status = _cli_handler(module, "game status")(ctx, {})
    assert status.status == 0
    assert "Game Desk" in status.text
    assert "region CA" in status.text and "unofficial" in status.text
    status_json = json.loads(
        _cli_handler(module, "game status")(ctx, {"json": True}).text
    )
    assert status_json["region"] == "CA" and status_json["currency"] == "CAD"

    search_cmd = _cli_handler(module, "game search")
    blank = search_cmd(ctx, {"query": "   "})
    assert blank.status == 1 and blank.text.startswith("✗")
    assert "query is required" in blank.text

    detail_cmd = _cli_handler(module, "game detail")
    missing = detail_cmd(ctx, {})
    assert missing.status == 1 and missing.text.startswith("✗")
    assert "appid is required" in missing.text

    news_cmd = _cli_handler(module, "game news")
    missing_news = news_cmd(ctx, {})
    assert missing_news.status == 1 and missing_news.text.startswith("✗")
    assert "appid is required" in missing_news.text

    players_cmd = _cli_handler(module, "game players")
    missing_players = players_cmd(ctx, {})
    assert missing_players.status == 1 and missing_players.text.startswith("✗")
    assert "appid is required" in missing_players.text


def test_testhost_tools_and_cli_end_to_end(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "/storesearch/" in url:
            return FakeResponse(STEAM_SEARCH_PAYLOAD)
        if "/appdetails" in url and "appids=620" in url:
            return FakeResponse(STEAM_DETAIL_PAID_PAYLOAD)
        if "/appdetails" in url and "appids=570" in url:
            return FakeResponse(STEAM_DETAIL_FREE_PAYLOAD)
        if "/featuredcategories" in url:
            return FakeResponse(STEAM_FEATURED_PAYLOAD)
        if "freeGamesPromotions" in url:
            return FakeResponse(EPIC_PAYLOAD)
        if "GetNewsForApp" in url:
            return FakeResponse(STEAM_NEWS_PAYLOAD)
        if "GetNumberOfCurrentPlayers" in url:
            return FakeResponse(STEAM_PLAYERS_PAYLOAD)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    fake_services = FakeServices(
        profile_home=tmp_path,
        settings={"region": "CA", "request_timeout_seconds": 9},
    )
    with TestHost(module.plugin, services=fake_services, plugin_id="game-desk") as host:
        status = host.call_tool("game_status", {})
        assert status["plugin"] == "game-desk"
        assert status["timeout_seconds"] == 9
        assert status["region"] == "CA"

        search = host.call_tool("game_search", {"query": "portal", "cc": "US"})
        assert search["count"] == 2
        assert search["results"][0]["appid"] == 620
        assert search["results"][0]["price"] == 2.49
        assert "US" in search["query"]["cc"]

        detail = host.call_tool("game_detail", {"appid": 620})
        assert detail["result"]["name"] == "Portal 2"
        assert detail["result"]["price"] == 2.49

        free_detail = host.call_tool("game_detail", {"appid": 570})
        assert free_detail["result"]["is_free"] is True
        assert free_detail["result"]["price"] is None

        freebies = host.call_tool("game_freebies", {"cc": "CA"})
        assert freebies["counts"] == {"epic_freebies": 1, "steam_specials": 2}
        assert freebies["results"][0]["source"] == "epic"

        news = host.call_tool("game_news", {"appid": 620, "limit": 5})
        assert news["count"] == 1
        assert news["results"][0]["title"] == "Portal 2 matchmaking update"

        players = host.call_tool("game_players", {"appid": 620})
        assert players["current_players"] == 4028

        # ToolParams schema rejections.
        for tool_name, payload in (
            ("game_search", {"query": ""}),
            ("game_search", {"query": "x", "cc": "FR"}),
            ("game_news", {"appid": 620, "limit": 11}),
            ("game_news", {"appid": 620, "limit": 0}),
            ("game_detail", {"appid": "abc"}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, payload)

        # Handler-level validation returns ToolError, never raises.
        whitespace = host.call_tool("game_search", {"query": "   "})
        assert isinstance(whitespace, ToolError)
        assert whitespace.details["reason"] == "invalid_arguments"
        bad_id = host.call_tool("game_detail", {"appid": 0})
        assert isinstance(bad_id, ToolError)
        assert bad_id.details["reason"] == "invalid_arguments"

        # CLI surfaces.
        root = host.run_command("game", {})
        assert root.status == 0 and "Usage: eva game" in root.text

        status_json = host.run_command("game status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["region"] == "CA"

        search_json = host.run_command(
            "game search", {"query": "portal", "cc": "CA", "json": True}
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 2 and payload["results"][0]["appid"] == 620

        detail_text = host.run_command("game detail", {"appid": "620"})
        assert detail_text.status == 0
        assert "Portal 2" in detail_text.text and "2.49 CAD" in detail_text.text

        freebies_text = host.run_command("game freebies", {"cc": "CA"})
        assert freebies_text.status == 0
        assert "Control Ultimate Edition" in freebies_text.text
        assert "Baldur's Gate 3" in freebies_text.text

        news_text = host.run_command("game news", {"appid": "620", "limit": 3})
        assert news_text.status == 0
        assert "Portal 2 matchmaking update" in news_text.text

        players_json = host.run_command("game players", {"appid": "620", "json": True})
        assert players_json.status == 0
        assert json.loads(players_json.text)["current_players"] == 4028
        players_text = host.run_command("game players", {"appid": "620"})
        assert players_text.status == 0 and "4,028" in players_text.text

        # CLI errors exit 1 with a leading ✗.
        bad_limit = host.run_command("game news", {"appid": "620", "limit": 99})
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        assert "limit" in bad_limit.text
        bad_id_cli = host.run_command("game detail", {"appid": "abc"})
        assert bad_id_cli.status == 1 and bad_id_cli.text.startswith("✗")
        assert "appid" in bad_id_cli.text
