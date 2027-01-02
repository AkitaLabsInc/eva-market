"""Boxing Desk: manifest, Boxerbook normalization, key handling, errors, CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from boxing_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 18, 30, tzinfo=UTC).timestamp()
ENV_NAMES = ("BOXERBOOK_API_KEY",)
SECRET = "bb-secret-key-12345"
ENV_SECRET = "bb-env-key-67890"
ATTRIBUTION = {
    "source": "Boxerbook",
    "license": "Boxerbook data terms",
    "terms": "https://boxerbook.com/terms#data",
    "url": "https://boxerbook.com/",
}

SCHEDULE = {
    "when": "30d",
    "from": "2027-01-02",
    "to": "2027-01-31",
    "country": None,
    "division": None,
    "truncated": False,
    "events": [
        {
            "id": 24508,
            "date": "2027-01-03",
            "start_utc": "2027-01-03T21:00Z",
            "venue": "Hard Rock Live",
            "city": "Hollywood",
            "country": "US",
            "promoter": "The Heavyweight Factory",
            "broadcasts": [{"platform": "CombatVision TV", "region": "worldwide", "url": None}],
            "url": "https://boxerbook.com/events/24508/2027-01-03-hollywood",
            "bouts": [
                {
                    "id": 211815,
                    "date": "2027-01-03",
                    "start_utc": "2027-01-03T21:00Z",
                    "status": "scheduled",
                    "a": {
                        "id": 21226,
                        "name": "Eridson Garcia",
                        "slug": "eridson-garcia-b21226",
                        "record": "24-2-0",
                        "country": "DO",
                    },
                    "b": {
                        "id": 2620,
                        "name": "Armando Martinez",
                        "slug": "armando-martinez-q124468229",
                        "record": "19-0-0",
                        "country": "CU",
                    },
                    "display": ["b", "a"],
                    "division": "lig",
                    "scheduled_rounds": 12,
                    "title_text": "WBA lightweight eliminator",
                    "main_event": True,
                    "url": "https://boxerbook.com/bouts/211815/eridson-garcia-vs-armando-martinez",
                    "forecast": {"p_a": 0.3393, "as_of": "2026-12-31", "run_id": 25},
                },
                {
                    "id": 211816,
                    "date": "2027-01-03",
                    "start_utc": "2027-01-03T21:00Z",
                    "status": "scheduled",
                    "a": {"id": 37394, "name": "Samuel Moses", "slug": "s", "record": "10-1-0"},
                    "b": {
                        "id": 26600,
                        "name": "Jahyden Franklin Britton",
                        "slug": "j",
                        "record": "11-0-0",
                    },
                    "display": ["a", "b"],
                    "division": "smid",
                    "scheduled_rounds": 10,
                    "title_text": "WBA-NABA super middleweight title",
                    "url": "https://boxerbook.com/bouts/211816/samuel-moses-vs-jahyden-franklin-britton",
                },
                "junk",
            ],
        },
        {
            "id": 23905,
            "date": "2027-01-04",
            "start_utc": "2027-01-04T12:00Z",
            "venue": None,
            "city": "Bangkok",
            "country": "TH",
            "promoter": None,
            "broadcasts": [
                {
                    "platform": "DAZN",
                    "region": "worldwide",
                    "url": "https://boxerbook.com/go/dazn",
                    "partner": True,
                    "included": False,
                },
                {"platform": "ESPN+", "region": "US", "url": "https://espn.example/"},
            ],
            "url": "https://boxerbook.com/events/23905/2027-01-04-bangkok",
            "bouts": [
                {
                    "id": 210239,
                    "date": "2027-01-04",
                    "start_utc": "2027-01-04T12:00Z",
                    "status": "scheduled",
                    "a": {"name": "Toka Khan Clary", "record": None, "country": "US"},
                    "b": {"name": "Abraham Nova", "record": "25-4-1", "country": "PR"},
                    "display": ["b", "a"],
                    "division": None,
                    "scheduled_rounds": None,
                    "title_text": None,
                    "url": "https://boxerbook.com/bouts/210239/toka-khan-clary-vs-abraham-nova",
                }
            ],
        },
    ],
    "url": "https://boxerbook.com/schedule",
    "attribution": ATTRIBUTION,
    "as_of": "2027-01-02T18:29:04Z",
}

RESULTS = {
    "days": 14,
    "from": "2026-12-20",
    "to": "2027-01-02",
    "country": None,
    "division": None,
    "truncated": False,
    "bouts": [
        {
            "id": 209672,
            "date": "2026-12-31",
            "a": {"id": 37180, "name": "Yuga Ozaki", "slug": "y", "record": None, "country": "JP"},
            "b": {"id": 25312, "name": "Arvin Magramo", "slug": "a", "record": "3-1-0", "country": "PH"},
            "display": ["b", "a"],
            "winner": "a",
            "method": "KO",
            "round": 4,
            "time": "2:25",
            "confirmation": "single_source",
            "division": "lfly",
            "title_text": None,
            "event_id": 23571,
            "url": "https://boxerbook.com/bouts/209672/yuga-ozaki-vs-arvin-magramo",
            "sources": [
                {"name": "World Boxing Council — Upcoming events", "url": "https://wbcboxing.com/en/events/x/"},
                {"name": "Dan Rafael's daily fight schedule", "url": "https://danrafael.substack.com/p/1"},
                {"name": "ESPN — Boxing schedule", "url": "https://www.espn.com/boxing/story/_/id/12508267/boxing-schedule"},
                {"name": "Japan Boxing Commission — Match schedule", "url": "https://jbc.or.jp/x/"},
                {"name": "News reports (whitelisted sports media)", "url": "https://efight.jp/result-1"},
                {"name": "English Wikipedia", "url": "https://en.wikipedia.org/wiki/Yuga_Ozaki"},
            ],
        },
        {
            "id": 210038,
            "date": "2026-12-31",
            "a": {"name": "Kazuto Ioka", "record": "32-5-1", "country": "JP"},
            "b": {"name": "Reymart Gaballo", "record": "31-2-0", "country": "PH"},
            "display": ["a", "b"],
            "winner": "b",
            "method": "RTD",
            "round": 1,
            "time": "3:00",
            "confirmation": "reciprocal",
            "division": "ban",
            "title_text": "IBF bantamweight eliminator",
            "event_id": 23571,
            "url": "https://boxerbook.com/bouts/210038/kazuto-ioka-vs-reymart-gaballo",
            "sources": [{"name": "English Wikipedia", "url": "https://en.wikipedia.org/wiki/Kazuto_Ioka"}],
        },
        {
            "id": 210039,
            "date": "2027-01-01",
            "a": {"name": "A Boxer", "record": "1-0-0"},
            "b": {"name": "B Boxer", "record": "0-1-0"},
            "display": ["a", "b"],
            "winner": "draw",
            "method": None,
            "round": None,
            "time": None,
            "confirmation": "single_source",
            "division": "hea",
            "title_text": "Heavyweight title",
            "url": "https://boxerbook.com/bouts/210039/a-vs-b",
            "sources": [],
        },
        "junk",
    ],
    "url": "https://boxerbook.com/results",
    "attribution": ATTRIBUTION,
    "as_of": "2027-01-02T18:29:06Z",
}

BOXER_SEARCH = {
    "query": "inoue",
    "results": [
        {
            "id": 1218,
            "slug": "naoya-inoue-q11372978",
            "name": "Naoya Inoue",
            "country": "JP",
            "division": "sban",
            "record": "33-0-0",
            "url": "https://boxerbook.com/boxers/naoya-inoue-q11372978",
        },
        {
            "id": 9711,
            "slug": "takuma-inoue-q27139351",
            "name": "Takuma Inoue",
            "country": "JP",
            "division": "ban",
            "record": "23-2-0",
            "url": "https://boxerbook.com/boxers/takuma-inoue-q27139351",
        },
    ],
    "url": "https://boxerbook.com/search?q=inoue",
    "attribution": ATTRIBUTION,
    "as_of": "2027-01-02T18:29:06Z",
}

BOXER_CARD = {
    "id": 1218,
    "slug": "naoya-inoue-q11372978",
    "name": "Naoya Inoue",
    "country": "JP",
    "sex": "male",
    "division": "sban",
    "record": {"w": 33, "l": 0, "d": 0, "ko": 26},
    "record_source": "bouts",
    "bouts_without_result": 0,
    "stance": "orthodox",
    "height_cm": 165,
    "reach_cm": 170,
    "birth_date": "1993-04-10",
    "nickname": "The Monster",
    "next_fight": {
        "bout_id": 999,
        "date": "2027-02-01",
        "start_utc": "2027-02-01T10:00Z",
        "opponent": {"id": 5, "name": "Some Challenger", "slug": "some-challenger"},
        "url": "https://boxerbook.com/bouts/999/naoya-inoue-vs-some-challenger",
    },
    "last_result": {
        "bout_id": 998,
        "date": "2026-09-01",
        "opponent": {"name": "Previous Opponent"},
        "result": "W",
        "method": "KO",
        "round": 5,
        "url": "https://boxerbook.com/bouts/998/x",
    },
    "rating": {"mu": 2500.0, "rd": 80.0, "division_rank": 1, "confidence": 0.95},
    "url": "https://boxerbook.com/boxers/naoya-inoue-q11372978",
    "attribution": ATTRIBUTION,
    "as_of": "2027-01-02T18:00:00Z",
}

STATUS = {
    "api_version": "1.0.0",
    "version": "4eaabcce-dee5-453a-b313-cb09a257081e",
    "rating_run": {"id": 25, "as_of": "2026-12-28"},
    "bouts": 207536,
    "boxers": 37255,
    "url": "https://boxerbook.com/",
    "attribution": ATTRIBUTION,
    "as_of": "2027-01-02T18:29:04Z",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _services(tmp_path, *, secrets=None, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings, secrets=secrets).to_services()


def _routes(**overrides):
    routes = {
        "/v1/schedule": SCHEDULE,
        "/v1/results": RESULTS,
        "/v1/boxers/search": BOXER_SEARCH,
        "/v1/boxers/1218": BOXER_CARD,
        "/v1/boxers/naoya-inoue-q11372978": BOXER_CARD,
        "/v1/status": STATUS,
    }
    routes.update(overrides)
    return routes


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _q(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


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


def _http_error(url, code, body=b"", headers=None):
    return urllib.error.HTTPError(url, code, "error", headers or {}, io.BytesIO(body))


def _fake_urlopen(routes):
    calls = []

    def fake(request, timeout=None):
        url = request.full_url
        calls.append((url, {k.lower(): v for k, v in request.header_items()}, timeout))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")

    return fake, calls


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["boxing_boxer", "boxing_results", "boxing_schedule", "boxing_status"]
    assert all(tool.toolset == "boxing-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for needle in (
        "name: boxing-desk",
        "kind: standalone",
        "version: 0.1.0",
        "manifest_version: 2",
        "author: Akita Labs",
        "license: MIT",
        "requires_hermes: \">=1.1.0\"",
        "provides_hooks: []",
        "provides_middleware: []",
        "  boxerbook_api_key:",
        "  request_timeout_seconds:",
        "name: BOXERBOOK_API_KEY",
        "boxerbook.com/v1",
        "OpenAPI 3.1",
        "betting",
        "advice",
    ):
        assert needle in text, needle
    cli_names = sorted(
        item.name for item in module.plugin.extensions if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["boxing", "boxing boxer", "boxing results", "boxing schedule", "boxing status"]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "eva boxing status" in readme
    assert "Boxerbook" in readme
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()


def test_status_no_network_and_key_resolution(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fail_fetch(url, headers):
        raise AssertionError(f"status must not fetch: {url}")

    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.BoxingStore(services, fetcher=fail_fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "boxing-desk"
    assert status["verified"] is True
    assert status["verified_at"] == "2027-01-02"
    assert status["timeout_seconds"] == 9.0
    assert status["base_url"] == "https://boxerbook.com/v1"
    auth = status["auth"]
    assert auth["key_configured"] is False
    assert auth["source"] is None
    assert auth["setting"] == "boxerbook_api_key"
    assert auth["env_names"] == ["BOXERBOOK_API_KEY"]
    assert "/v1/boxers/{id}" in auth["key_required_for"]
    assert "developers/account" in auth["free_key_url"]
    rate = status["rate_limits"]
    assert "60 requests per minute" in rate["keyless"]
    assert "50 requests per day" in rate["keyless"]
    assert "400 bouts" in rate["lists"]
    assert "truncated=true" in rate["lists"]
    assert status["limits"]["schedule"]["when"] == ["today", "tonight", "weekend", "30d"]
    assert status["limits"]["results"]["days_max"] == 14
    assert "no_arbitrary_date_range" in status["limits"]
    assert "no boxing_news tool" in status["coverage"]["news"]
    caveat_blob = " ".join(status["caveats"])
    assert "Sanctioning bodies vary" in caveat_blob
    assert "Records may lag" in caveat_blob
    assert "betting advice" in caveat_blob
    assert "single_source" in caveat_blob
    assert any("401" in item and "nokey" in item for item in status["verification"])
    assert any("not live-tested" in item or "not called with a valid key" in item for item in status["unverified"])

    settings_store = store_mod.BoxingStore(
        _services(tmp_path, boxerbook_api_key=SECRET), fetcher=fail_fetch, clock=lambda: NOW
    )
    settings_status = settings_store.status()
    assert settings_status["auth"]["key_configured"] is True
    assert settings_status["auth"]["source"] == "settings"
    assert settings_status["settings"]["boxerbook_api_key"] == "configured"
    assert SECRET not in json.dumps(settings_status)

    env_store = store_mod.BoxingStore(
        _services(tmp_path, secrets={"BOXERBOOK_API_KEY": ENV_SECRET}), fetcher=fail_fetch, clock=lambda: NOW
    )
    env_status = env_store.status()
    assert env_status["auth"]["key_configured"] is True
    assert env_status["auth"]["source"] == "env"
    assert ENV_SECRET not in json.dumps(env_status)

    monkeypatch.setenv("BOXERBOOK_API_KEY", ENV_SECRET)
    os_env_store = store_mod.BoxingStore(_services(tmp_path), fetcher=fail_fetch, clock=lambda: NOW)
    assert os_env_store.status()["auth"]["source"] == "env"

    both = store_mod.BoxingStore(
        _services(tmp_path, boxerbook_api_key=SECRET, secrets={"BOXERBOOK_API_KEY": ENV_SECRET}),
        fetcher=fail_fetch,
        clock=lambda: NOW,
    )
    profile = both._resolve_key()
    assert profile == (SECRET, "settings")

    clamped = store_mod.BoxingStore(
        _services(tmp_path, request_timeout_seconds=999), fetcher=fail_fetch, clock=lambda: NOW
    )
    assert clamped.status()["timeout_seconds"] == 120.0


def test_schedule_normalization_and_filters(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.schedule("30d")
    assert result["ok"] is True
    assert result["when"] == "30d"
    assert result["from"] == "2027-01-02" and result["to"] == "2027-01-31"
    assert result["truncated"] is False
    assert result["events_total"] == 2
    assert result["count"] == 3 and result["total_bouts"] == 3
    assert result["attribution"]["source"] == "Boxerbook"
    assert result["as_of"] == "2027-01-02T18:29:04Z"
    url, headers = calls[0]
    assert url.startswith("https://boxerbook.com/v1/schedule?")
    assert _q(url) == {"when": ["30d"]}
    assert headers["User-Agent"].startswith("EvaBoxingDesk/0.1")
    assert headers["Accept"] == "application/json"
    assert "Authorization" not in headers

    first = result["bouts"][0]
    assert first["date"] == "2027-01-03"
    assert first["start_utc"] == "2027-01-03T21:00Z"
    assert first["fighters"] == [
        {"name": "Armando Martinez", "record": "19-0-0", "country": "CU"},
        {"name": "Eridson Garcia", "record": "24-2-0", "country": "DO"},
    ]
    assert first["title"] == "WBA lightweight eliminator"
    assert first["division"] == "lig"
    assert first["weight_class"] == "Lightweight"
    assert first["scheduled_rounds"] == 12
    assert first["main_event"] is True
    assert first["status"] == "scheduled"
    assert first["venue"] == "Hard Rock Live"
    assert first["city"] == "Hollywood"
    assert first["country"] == "US"
    assert first["promoter"] == "The Heavyweight Factory"
    assert first["broadcaster"] == "CombatVision TV"
    assert first["broadcasts"] == [{"platform": "CombatVision TV", "region": "worldwide"}]
    assert first["url"] == "https://boxerbook.com/bouts/211815/eridson-garcia-vs-armando-martinez"
    assert first["event_id"] == 24508
    assert first["event_url"] == "https://boxerbook.com/events/24508/2027-01-03-hollywood"

    second = result["bouts"][1]
    assert [f["name"] for f in second["fighters"]] == ["Samuel Moses", "Jahyden Franklin Britton"]
    assert second["weight_class"] == "Super middleweight"
    assert second["main_event"] is None
    assert second["scheduled_rounds"] == 10

    third = result["bouts"][2]
    assert third["city"] == "Bangkok" and third["country"] == "TH"
    assert third["venue"] is None and third["promoter"] is None
    assert [f["name"] for f in third["fighters"]] == ["Abraham Nova", "Toka Khan Clary"]
    assert third["fighters"][1]["record"] is None
    assert third["broadcaster"] == "DAZN, ESPN+"
    assert third["broadcasts"][0] == {
        "platform": "DAZN",
        "region": "worldwide",
        "url": "https://boxerbook.com/go/dazn",
        "partner": True,
        "included": False,
    }
    assert third["division"] is None and third["weight_class"] is None
    assert third["title"] is None and third["scheduled_rounds"] is None

    fetch2, calls2 = _fetcher(_routes())
    store2 = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    limited = store2.schedule("30d", limit=2)
    assert limited["count"] == 2 and limited["total_bouts"] == 3

    fetch_filter, calls_filter = _fetcher(
        {"/v1/schedule": {**SCHEDULE, "when": "weekend", "country": "GB", "division": "hea"}}
    )
    filter_store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch_filter, clock=lambda: NOW)
    filtered = filter_store.schedule("weekend", country="gb", division="hea", limit=5)
    q = _q(calls_filter[-1][0])
    assert q == {"when": ["weekend"], "country": ["GB"], "division": ["hea"]}
    assert filtered["when"] == "weekend"
    assert filtered["country"] == "GB" and filtered["division"] == "hea"

    fetch_empty, _ = _fetcher({"/v1/schedule": {"when": "today", "events": [], "truncated": True}})
    empty_store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch_empty, clock=lambda: NOW)
    empty = empty_store.schedule("today")
    assert empty["count"] == 0 and empty["total_bouts"] == 0
    assert empty["truncated"] is True

    for kwargs, reason in (
        ({"when": "month"}, "invalid_when"),
        ({"when": "30d", "country": "USA"}, "invalid_country"),
        ({"when": "30d", "country": "U1"}, "invalid_country"),
        ({"when": "30d", "division": "Heavy Weight!"}, "invalid_division"),
        ({"when": "30d", "limit": 0}, "invalid_limit"),
        ({"when": "30d", "limit": 26}, "invalid_limit"),
    ):
        with pytest.raises(store_mod.BoxingError) as info:
            store.schedule(**kwargs)
        assert info.value.reason == reason, kwargs


def test_results_normalization_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.results(days=14, limit=2)
    assert result["ok"] is True
    assert result["days"] == 14
    assert result["from"] == "2026-12-20" and result["to"] == "2027-01-02"
    assert result["count"] == 2 and result["total_results"] == 3
    assert result["truncated"] is False
    url = calls[0][0]
    assert url.startswith("https://boxerbook.com/v1/results?")
    assert _q(url) == {"days": ["14"]}

    first = result["bouts"][0]
    assert first["date"] == "2026-12-31"
    assert first["fighters"] == [
        {"name": "Arvin Magramo", "record": "3-1-0", "country": "PH"},
        {"name": "Yuga Ozaki", "record": None, "country": "JP"},
    ]
    assert first["winner"] == "Yuga Ozaki"
    assert first["outcome"] == "a"
    assert first["result"] == "KO (round 4, 2:25)"
    assert first["method"] == "KO" and first["round"] == 4 and first["time"] == "2:25"
    assert first["division"] == "lfly" and first["weight_class"] == "Light flyweight"
    assert first["confirmation"] == "single_source"
    assert first["sources_total"] == 6 and len(first["sources"]) == 5
    assert first["sources"][0]["name"] == "World Boxing Council — Upcoming events"
    assert first["event_id"] == 23571
    assert first["title"] is None

    second = result["bouts"][1]
    assert [f["name"] for f in second["fighters"]] == ["Kazuto Ioka", "Reymart Gaballo"]
    assert second["winner"] == "Reymart Gaballo"
    assert second["outcome"] == "b"
    assert second["result"] == "RTD (round 1, 3:00)"
    assert second["title"] == "IBF bantamweight eliminator"
    assert second["weight_class"] == "Bantamweight"
    assert second["confirmation"] == "reciprocal"
    assert second["sources_total"] == 1

    fetch_all, _ = _fetcher(_routes())
    all_store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch_all, clock=lambda: NOW)
    third = all_store.results(days=14, limit=3)["bouts"][2]
    assert third["winner"] == "Draw"
    assert third["outcome"] == "draw"
    assert third["result"] is None
    assert third["method"] is None
    assert third["weight_class"] == "Heavyweight"
    assert third["sources"] == [] and third["sources_total"] == 0

    fetch_empty, _ = _fetcher({"/v1/results": {"days": 2, "bouts": [], "truncated": False}})
    empty_store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch_empty, clock=lambda: NOW)
    empty = empty_store.results()
    assert empty["count"] == 0 and empty["total_results"] == 0

    fetch_filter, calls_filter = _fetcher(_routes())
    filter_store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch_filter, clock=lambda: NOW)
    filter_store.results(days=7, country="us", division="hea", limit=1)
    assert _q(calls_filter[0][0]) == {"days": ["7"], "country": ["US"], "division": ["hea"]}

    for kwargs, reason in (
        ({"days": 0}, "invalid_days"),
        ({"days": 15}, "invalid_days"),
        ({"days": True}, "invalid_days"),
        ({"days": "abc"}, "invalid_days"),
        ({"days": 2, "country": "USA"}, "invalid_country"),
        ({"days": 2, "division": "bad code"}, "invalid_division"),
        ({"days": 2, "limit": 0}, "invalid_limit"),
        ({"days": 2, "limit": 26}, "invalid_limit"),
    ):
        with pytest.raises(store_mod.BoxingError) as info:
            store.results(**kwargs)
        assert info.value.reason == reason, kwargs


def test_boxer_keyless_search_and_key_required(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.boxer(query="Naoya Inoue")
    assert result["ok"] is True
    assert result["key_configured"] is False
    assert result["detail_limited"] is True
    assert result["matched_by"] == "exact_name"
    assert result["count"] == 2
    assert len(result["candidates"]) == 2
    boxer = result["boxer"]
    assert boxer["id"] == 1218
    assert boxer["name"] == "Naoya Inoue"
    assert boxer["nickname"] is None
    assert boxer["record"] == "33-0-0"
    assert boxer["record_detail"] is None
    assert boxer["division"] == "sban"
    assert boxer["weight_class"] == "Super bantamweight"
    assert boxer["country"] == "JP"
    assert boxer["stance"] is None and boxer["height"] is None and boxer["reach"] is None
    assert boxer["profile_url"] == "https://boxerbook.com/boxers/naoya-inoue-q11372978"
    assert "boxerbook_api_key" in result["note"]
    assert "BOXERBOOK_API_KEY" in result["note"]
    assert "developers/account" in result["note"]
    assert len(calls) == 1
    url, headers = calls[0]
    assert url.startswith("https://boxerbook.com/v1/boxers/search?")
    assert _q(url) == {"q": ["Naoya Inoue"]}
    assert "Authorization" not in headers

    fetch2, calls2 = _fetcher(_routes())
    store2 = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    partial = store2.boxer(query="inoue", limit=1)
    assert partial["matched_by"] == "first_search_result"
    assert partial["count"] == 2 and len(partial["candidates"]) == 1
    assert partial["boxer"]["name"] == "Naoya Inoue"

    fetch3, calls3 = _fetcher({"/v1/boxers/search": {"results": []}})
    store3 = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch3, clock=lambda: NOW)
    with pytest.raises(store_mod.BoxingError) as info:
        store3.boxer(query="Nobody Here")
    assert info.value.reason == "not_found"

    def forbidden_fetch(url, headers):
        raise AssertionError(f"keyless id lookup must not fetch: {url}")

    keyless_store = store_mod.BoxingStore(_services(tmp_path), fetcher=forbidden_fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.BoxingError) as info:
        keyless_store.boxer(id="1218")
    assert info.value.reason == "key_required"
    text = str(info.value)
    assert "API key" in text
    assert "developers/account" in text
    assert "boxerbook_api_key" in text and "BOXERBOOK_API_KEY" in text
    assert "401" in text

    for kwargs, reason in (
        ({}, "invalid_arguments"),
        ({"query": "Naoya Inoue", "id": "1218"}, "invalid_arguments"),
        ({"query": "N"}, "invalid_query"),
        ({"query": "x" * 81}, "invalid_query"),
        ({"id": "bad id!"}, "invalid_id"),
        ({"query": "Naoya", "limit": 0}, "invalid_limit"),
        ({"query": "Naoya", "limit": 26}, "invalid_limit"),
    ):
        with pytest.raises(store_mod.BoxingError) as info:
            store.boxer(**kwargs)
        assert info.value.reason == reason, kwargs


def test_boxer_with_key_full_card_and_redaction(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, boxerbook_api_key=SECRET)
    fetch, calls = _fetcher(_routes())
    store = store_mod.BoxingStore(services, fetcher=fetch, clock=lambda: NOW)

    by_id = store.boxer(id="1218")
    assert by_id["key_configured"] is True
    assert by_id["key_source"] == "settings"
    assert by_id["detail_limited"] is False
    assert by_id["matched_by"] == "id"
    assert len(calls) == 1
    assert calls[0][0] == "https://boxerbook.com/v1/boxers/1218"
    assert calls[0][1]["Authorization"] == f"Bearer {SECRET}"
    card = by_id["boxer"]
    assert card["name"] == "Naoya Inoue"
    assert card["nickname"] == "The Monster"
    assert card["record"] == "33-0-0"
    assert card["record_detail"] == {"w": 33, "l": 0, "d": 0, "ko": 26}
    assert card["record_source"] == "bouts"
    assert card["bouts_without_result"] == 0
    assert card["division"] == "sban" and card["weight_class"] == "Super bantamweight"
    assert card["country"] == "JP" and card["sex"] == "male"
    assert card["stance"] == "orthodox"
    assert card["height_cm"] == 165.0 and card["reach_cm"] == 170.0
    assert card["height"] == "165 cm" and card["reach"] == "170 cm"
    assert card["birth_date"] == "1993-04-10"
    assert card["profile_url"] == "https://boxerbook.com/boxers/naoya-inoue-q11372978"
    assert card["next_fight"] == {
        "bout_id": 999,
        "date": "2027-02-01",
        "start_utc": "2027-02-01T10:00Z",
        "opponent": "Some Challenger",
        "url": "https://boxerbook.com/bouts/999/naoya-inoue-vs-some-challenger",
    }
    assert card["last_result"]["result"] == "W"
    assert card["last_result"]["round"] == 5
    assert card["rating"] == {"mu": 2500.0, "rd": 80.0, "division_rank": 1, "confidence": 0.95}
    assert card["as_of"] == "2027-01-02T18:00:00Z"
    blob = json.dumps(by_id)
    assert SECRET not in blob
    assert by_id["source_url"] == "https://boxerbook.com/v1/boxers/1218"

    fetch2, calls2 = _fetcher(_routes())
    store2 = store_mod.BoxingStore(services, fetcher=fetch2, clock=lambda: NOW)
    by_query = store2.boxer(query="Naoya Inoue")
    assert by_query["key_configured"] is True
    assert by_query["detail_limited"] is False
    assert by_query["matched_by"] == "exact_name"
    assert by_query["boxer"]["nickname"] == "The Monster"
    assert len(by_query["candidates"]) == 2
    assert len(calls2) == 2
    assert "Authorization" not in calls2[0][1]
    assert calls2[0][0].startswith("https://boxerbook.com/v1/boxers/search?")
    assert calls2[1][0] == "https://boxerbook.com/v1/boxers/1218"
    assert calls2[1][1]["Authorization"] == f"Bearer {SECRET}"
    assert by_query["source_urls"] == [calls2[0][0], "https://boxerbook.com/v1/boxers/1218"]
    assert SECRET not in json.dumps(by_query)

    fetch3, calls3 = _fetcher(_routes())
    store3 = store_mod.BoxingStore(services, fetcher=fetch3, clock=lambda: NOW)
    by_slug = store3.boxer(id="naoya-inoue-q11372978")
    assert calls3[0][0] == "https://boxerbook.com/v1/boxers/naoya-inoue-q11372978"
    assert by_slug["boxer"]["name"] == "Naoya Inoue"

    env_services = _services(tmp_path, secrets={"BOXERBOOK_API_KEY": ENV_SECRET})
    fetch4, calls4 = _fetcher(_routes())
    env_store = store_mod.BoxingStore(env_services, fetcher=fetch4, clock=lambda: NOW)
    env_result = env_store.boxer(id="1218")
    assert env_result["key_source"] == "env"
    assert calls4[0][1]["Authorization"] == f"Bearer {ENV_SECRET}"
    assert ENV_SECRET not in json.dumps(env_result)

    monkeypatch.setenv("BOXERBOOK_API_KEY", ENV_SECRET)
    fetch5, calls5 = _fetcher(_routes())
    os_store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch5, clock=lambda: NOW)
    os_result = os_store.boxer(id="1218")
    assert os_result["key_source"] == "env"
    assert calls5[0][1]["Authorization"] == f"Bearer {ENV_SECRET}"

    both_services = _services(tmp_path, boxerbook_api_key=SECRET, secrets={"BOXERBOOK_API_KEY": ENV_SECRET})
    fetch6, calls6 = _fetcher(_routes())
    both_store = store_mod.BoxingStore(both_services, fetcher=fetch6, clock=lambda: NOW)
    both_store.boxer(id="1218")
    assert calls6[0][1]["Authorization"] == f"Bearer {SECRET}"
    assert ENV_SECRET not in calls6[0][1]["Authorization"]

    # Invalid key: 401 becomes auth_failed with the key redacted from the upstream detail.
    body = json.dumps(
        {
            "type": "https://boxerbook.com/developers#error-401",
            "title": "Invalid or revoked API key",
            "status": 401,
            "detail": f"bad key {SECRET} rejected",
            "limit": "key",
        }
    ).encode()
    fetch_bad, _ = _fetcher({"/v1/boxers/1218": _http_error("https://boxerbook.com/v1/boxers/1218", 401, body)})
    bad_store = store_mod.BoxingStore(services, fetcher=fetch_bad, clock=lambda: NOW)
    with pytest.raises(store_mod.BoxingError) as info:
        bad_store.boxer(id="1218")
    assert info.value.reason == "auth_failed"
    assert info.value.status == 401
    message = str(info.value)
    assert "rejected the API key" in message
    assert "Invalid or revoked API key" in message
    assert "limit=key" in message
    assert SECRET not in message
    assert "***" in message


def test_error_mapping_and_bad_shapes(tmp_path):
    store_mod = submodule("store")
    cases = (
        ("/v1/schedule", 429, b'{"title": "Too many requests", "detail": "Daily limit reached", "limit": "day"}', {"Retry-After": "120"}, "rate_limited", "rate limit reached"),
        ("/v1/schedule", 400, b'{"title": "Invalid parameter", "detail": "bad when"}', None, "bad_request", "bad when"),
        ("/v1/schedule", 404, b"<html>Not Found</html>", None, "not_found", "not found"),
        ("/v1/schedule", 503, b'{"detail": "maintenance"}', None, "upstream_error", "maintenance"),
        ("/v1/schedule", 401, b'{"title": "API key required", "limit": "nokey"}', None, "key_required", "limit=nokey"),
    )
    for marker, code, body, headers, reason, needle in cases:
        routes = _routes()
        routes[marker] = _http_error("https://boxerbook.com/v1/schedule", code, body, headers)
        fetch, _ = _fetcher(routes)
        store = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.BoxingError) as info:
            store.schedule("30d")
        assert info.value.reason == reason, code
        assert info.value.status == code
        assert needle in str(info.value)
        if code == 429:
            assert "Retry-After: 120 seconds" in str(info.value)
            assert "60 requests/minute and 50/day" in str(info.value)
            assert "limit=day" in str(info.value)

    fetch_net, _ = _fetcher({"/v1/schedule": RuntimeError("boom")})
    store_net = store_mod.BoxingStore(_services(tmp_path), fetcher=fetch_net, clock=lambda: NOW)
    with pytest.raises(store_mod.BoxingError) as info:
        store_net.schedule()
    assert info.value.reason == "network"
    assert "RuntimeError" in str(info.value)

    keyed_services = _services(tmp_path, boxerbook_api_key=SECRET)
    bad_shapes = (
        ("/v1/schedule", {"events": "nope"}, False, lambda s: s.schedule("30d")),
        ("/v1/results", {"bouts": "nope"}, False, lambda s: s.results(2)),
        ("/v1/boxers/search", {"results": "nope"}, False, lambda s: s.boxer(query="Naoya")),
        ("/v1/boxers/1218", {"name": ""}, True, lambda s: s.boxer(id="1218")),
        ("/v1/boxers/1218", ["not", "an", "object"], True, lambda s: s.boxer(id="1218")),
        ("/v1/schedule", ["not", "an", "object"], False, lambda s: s.schedule("30d")),
    )
    for marker, payload, keyed, call in bad_shapes:
        routes = _routes()
        routes[marker] = payload
        fetch, _ = _fetcher(routes)
        store = store_mod.BoxingStore(keyed_services if keyed else _services(tmp_path), fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.BoxingError) as info:
            call(store)
        assert info.value.reason == "bad_upstream_response", marker


def test_tool_handlers_return_toolerror_and_pass_params(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)
    original_boxer = store_mod.BoxingStore.boxer

    def boom(*args, **kwargs):
        raise store_mod.BoxingError("Boxerbook rate limit reached (HTTP 429).", reason="rate_limited", status=429)

    for name in ("status", "schedule", "results", "boxer"):
        monkeypatch.setattr(store_mod.BoxingStore, name, boom)
    calls = (
        ("status", lambda: tools_mod.status(services)),
        ("schedule", lambda: tools_mod.schedule(services, tools_mod.ScheduleParams())),
        ("results", lambda: tools_mod.results(services, tools_mod.ResultsParams())),
        ("boxer", lambda: tools_mod.boxer(services, tools_mod.BoxerParams(query="Naoya")),),
    )
    for name, call in calls:
        result = call()
        assert isinstance(result, ToolError), name
        assert "rate limit reached" in result.message
        assert result.details["reason"] == "rate_limited"
        assert result.details["status"] == 429

    def kaboom(*args, **kwargs):
        raise RuntimeError("unexpected")

    for name in ("status", "schedule", "results", "boxer"):
        monkeypatch.setattr(store_mod.BoxingStore, name, kaboom)
    for name, call in calls:
        result = call()
        assert isinstance(result, ToolError), name
        assert name in result.message
        assert result.details["reason"] == "error"

    captured = {}

    def fake_schedule(self, when="30d", *, country=None, division=None, limit=10):
        captured["schedule"] = (when, country, division, limit)
        return {"ok": True}

    def fake_results(self, days=2, *, country=None, division=None, limit=10):
        captured["results"] = (days, country, division, limit)
        return {"ok": True}

    def fake_boxer(self, *, query=None, id=None, limit=10):
        captured["boxer"] = (query, id, limit)
        return {"ok": True}

    monkeypatch.setattr(store_mod.BoxingStore, "schedule", fake_schedule)
    monkeypatch.setattr(store_mod.BoxingStore, "results", fake_results)
    monkeypatch.setattr(store_mod.BoxingStore, "boxer", fake_boxer)
    assert tools_mod.schedule(
        services, tools_mod.ScheduleParams(when="weekend", country="GB", division="hea", limit=5)
    ) == {"ok": True}
    assert tools_mod.results(
        services, tools_mod.ResultsParams(days=7, country="US", division="wel", limit=4)
    ) == {"ok": True}
    assert tools_mod.boxer(services, tools_mod.BoxerParams(query="Naoya", limit=3)) == {"ok": True}
    assert captured["schedule"] == ("weekend", "GB", "hea", 5)
    assert captured["results"] == (7, "US", "wel", 4)
    assert captured["boxer"] == ("Naoya", None, 3)

    # Real handler path without a key: boxer by id returns key_required, not an exception.
    services_no_key = _services(tmp_path)
    monkeypatch.setattr(store_mod.BoxingStore, "boxer", original_boxer)
    keyless = tools_mod.boxer(services_no_key, tools_mod.BoxerParams(id="1218"))
    assert isinstance(keyless, ToolError)
    assert keyless.details["reason"] == "key_required"
    assert tools_mod.BoxerParams(id=1218).id == 1218
    keyless_int = tools_mod.boxer(services_no_key, tools_mod.BoxerParams(id=1218))
    assert isinstance(keyless_int, ToolError)
    assert keyless_int.details["reason"] == "key_required"

    with pytest.raises(Exception):
        tools_mod.ScheduleParams(when="month")
    with pytest.raises(Exception):
        tools_mod.ScheduleParams(limit=0)
    with pytest.raises(Exception):
        tools_mod.ResultsParams(days=15)
    with pytest.raises(Exception):
        tools_mod.BoxerParams(query="N")
    with pytest.raises(Exception):
        tools_mod.BoxerParams(query="Naoya", extra="nope")


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    routes = {
        "/v1/schedule": SCHEDULE,
        "/v1/results": RESULTS,
        "/v1/boxers/search": BOXER_SEARCH,
        "/v1/boxers/1218": BOXER_CARD,
    }
    fake, calls = _fake_urlopen(routes)
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake)
    services = _services(tmp_path, request_timeout_seconds=9, boxerbook_api_key=SECRET)
    store = store_mod.BoxingStore(services, clock=lambda: NOW)

    result = store.schedule("weekend", country="us")
    assert result["count"] == 3
    url, headers, timeout = calls[0]
    assert url.startswith("https://boxerbook.com/v1/schedule?")
    assert _q(url) == {"when": ["weekend"], "country": ["US"]}
    assert headers["user-agent"].startswith("EvaBoxingDesk/0.1")
    assert headers["accept"] == "application/json"
    assert "authorization" not in headers
    assert timeout == 9.0

    boxer = store.boxer(query="Naoya Inoue")
    assert boxer["boxer"]["nickname"] == "The Monster"
    assert len(calls) == 3
    assert calls[1][0].startswith("https://boxerbook.com/v1/boxers/search?")
    assert "authorization" not in calls[1][1]
    assert calls[2][0] == "https://boxerbook.com/v1/boxers/1218"
    assert calls[2][1]["authorization"] == f"Bearer {SECRET}"
    assert SECRET not in json.dumps(boxer)

    def fresh_store(key=True):
        svc = _services(tmp_path, request_timeout_seconds=9, boxerbook_api_key=SECRET if key else "")
        return store_mod.BoxingStore(svc, clock=lambda: NOW)

    def rate_limited(request, timeout=None):
        raise _http_error(
            request.full_url,
            429,
            b'{"title": "Too many requests", "detail": "Daily limit", "limit": "day"}',
            {"Retry-After": "60"},
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.BoxingError) as info:
        fresh_store().schedule()
    assert info.value.reason == "rate_limited"
    assert "Retry-After: 60 seconds" in str(info.value)
    assert "limit=day" in str(info.value)

    def not_found(request, timeout=None):
        raise _http_error(request.full_url, 404, b"<html>404</html>")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", not_found)
    with pytest.raises(store_mod.BoxingError) as info:
        fresh_store().results(2)
    assert info.value.reason == "not_found"

    def unauthorized(request, timeout=None):
        raise _http_error(
            request.full_url,
            401,
            f'{{"title": "Invalid key", "detail": "key {SECRET} is invalid", "limit": "key"}}'.encode(),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", unauthorized)
    with pytest.raises(store_mod.BoxingError) as info:
        fresh_store().boxer(id="1218")
    assert info.value.reason == "auth_failed"
    assert SECRET not in str(info.value)
    assert "***" in str(info.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.BoxingError) as info:
        fresh_store().schedule()
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.BoxingError) as info:
        fresh_store().schedule()
    assert info.value.reason == "bad_upstream_response"


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="boxing-desk", services=services)
    fake, _calls = _fake_urlopen(_routes())
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake)

    root_cmd = _cli_handler(module, "boxing")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva boxing status" in root_result.text
    assert "Boxerbook" in root_result.text
    assert "betting advice" in root_result.text

    status_cmd = _cli_handler(module, "boxing status")
    status_human = status_cmd(ctx, {"json": False})
    assert status_human.status == 0
    assert "Boxing Desk:" in status_human.text
    assert "no API key" in status_human.text
    assert "developers/account" in status_human.text
    assert "50/day" in status_human.text
    status_json = status_cmd(ctx, {"json": True})
    assert status_json.status == 0
    parsed = json.loads(status_json.text)
    assert parsed["ok"] is True
    assert parsed["auth"]["key_configured"] is False
    assert parsed["rate_limits"]["keyless"].startswith("60 requests")

    schedule_cmd = _cli_handler(module, "boxing schedule")
    schedule_human = schedule_cmd(
        ctx, {"when": "30d", "country": None, "division": None, "limit": 10, "json": False}
    )
    assert schedule_human.status == 0
    assert "Boxing schedule [30d]: 3 of 3 bouts" in schedule_human.text
    assert "Armando Martinez (19-0-0) vs Eridson Garcia (24-2-0)" in schedule_human.text
    assert "WBA lightweight eliminator" in schedule_human.text
    assert "TV: CombatVision TV" in schedule_human.text
    schedule_json = schedule_cmd(
        ctx, {"when": "30d", "country": None, "division": None, "limit": 2, "json": True}
    )
    parsed_sched = json.loads(schedule_json.text)
    assert parsed_sched["count"] == 2 and parsed_sched["total_bouts"] == 3
    schedule_bad = schedule_cmd(
        ctx, {"when": "month", "country": None, "division": None, "limit": 10, "json": False}
    )
    assert schedule_bad.status == 1 and schedule_bad.text.startswith("✗")

    results_cmd = _cli_handler(module, "boxing results")
    results_human = results_cmd(
        ctx, {"days": 14, "country": None, "division": None, "limit": 2, "json": False}
    )
    assert results_human.status == 0
    assert "Boxing results [last 14 day(s)]: 2 of 3 bouts" in results_human.text
    assert "Yuga Ozaki (KO (round 4, 2:25))" in results_human.text
    assert "confirmation: single_source" in results_human.text
    assert "6 source(s)" in results_human.text
    results_json = results_cmd(
        ctx, {"days": 14, "country": None, "division": None, "limit": 3, "json": True}
    )
    parsed_results = json.loads(results_json.text)
    assert parsed_results["bouts"][2]["winner"] == "Draw"
    results_bad = results_cmd(
        ctx, {"days": 15, "country": None, "division": None, "limit": 10, "json": False}
    )
    assert results_bad.status == 1 and results_bad.text.startswith("✗")

    boxer_cmd = _cli_handler(module, "boxing boxer")
    boxer_query = boxer_cmd(ctx, {"query": "Naoya Inoue", "id": None, "limit": 10, "json": False})
    assert boxer_query.status == 0
    assert "Naoya Inoue" in boxer_query.text
    assert "record: 33-0-0" in boxer_query.text
    assert "limited:" in boxer_query.text
    boxer_query_json = boxer_cmd(ctx, {"query": "Naoya Inoue", "id": None, "limit": 10, "json": True})
    parsed_boxer = json.loads(boxer_query_json.text)
    assert parsed_boxer["detail_limited"] is True
    assert parsed_boxer["matched_by"] == "exact_name"
    missing = boxer_cmd(ctx, {"query": None, "id": None, "limit": 10, "json": False})
    assert missing.status == 1
    assert missing.text.startswith("✗ Provide --query")
    keyless_id = boxer_cmd(ctx, {"query": None, "id": "1218", "limit": 10, "json": False})
    assert keyless_id.status == 1
    assert keyless_id.text.startswith("✗")
    assert "API key" in keyless_id.text

    keyed_services = _services(tmp_path, boxerbook_api_key=SECRET)
    keyed_ctx = CliContext(plugin_id="boxing-desk", services=keyed_services)
    keyed_id = boxer_cmd(keyed_ctx, {"query": None, "id": "1218", "limit": 10, "json": False})
    assert keyed_id.status == 0
    assert "Naoya Inoue — The Monster" in keyed_id.text
    assert "height: 165 cm" in keyed_id.text
    assert "next fight: 2027-02-01 vs Some Challenger" in keyed_id.text
    keyed_json = boxer_cmd(keyed_ctx, {"query": None, "id": "1218", "limit": 10, "json": True})
    parsed_keyed = json.loads(keyed_json.text)
    assert parsed_keyed["key_configured"] is True
    assert parsed_keyed["boxer"]["nickname"] == "The Monster"
    assert SECRET not in keyed_json.text

    def failed(self, *args, **kwargs):
        raise store_mod.BoxingError("Boxerbook schedule: rate limit reached (HTTP 429).", reason="rate_limited")

    monkeypatch.setattr(store_mod.BoxingStore, "schedule", failed)
    failed_schedule = schedule_cmd(
        ctx, {"when": "30d", "country": None, "division": None, "limit": 10, "json": False}
    )
    assert failed_schedule.status == 1
    assert failed_schedule.text.startswith("✗")
    assert "rate limit" in failed_schedule.text

    monkeypatch.setattr(store_mod.BoxingStore, "status", failed)
    failed_status = status_cmd(ctx, {"json": False})
    assert failed_status.status == 1 and failed_status.text.startswith("✗")
