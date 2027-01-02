"""Fight Desk: manifest, ESPN/smackdownonyou normalization, errors, CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from fight_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()

ESPN_SCOREBOARD = {
    "events": [
        {
            "id": "600062421",
            "date": "2027-01-16T22:00Z",
            "name": "UFC Fight Night: Rodriguez vs. Garcia",
            "shortName": "UFC Fight Night",
            "status": {"type": {"state": "pre", "description": "Scheduled", "completed": False}},
            "venues": [
                {
                    "fullName": "American Airlines Center",
                    "address": {"city": "Dallas", "state": "TX", "country": "USA"},
                }
            ],
            "links": [
                {"href": "https://www.espn.com/mma/fightcenter/_/id/600062421/league/ufc"}
            ],
            "competitions": [
                {
                    "type": {"abbreviation": "Middleweight"},
                    "status": {
                        "featured": False,
                        "type": {"state": "pre", "description": "Scheduled", "completed": False},
                    },
                    "competitors": [
                        {
                            "order": 2,
                            "winner": False,
                            "athlete": {"fullName": "Douglas da Lapa", "flag": {"alt": "Brazil"}},
                            "records": [{"summary": "7-0-0"}],
                        },
                        {
                            "order": 1,
                            "winner": False,
                            "athlete": {"fullName": "Jackson McVey", "flag": {"alt": "USA"}},
                            "records": [{"summary": "8-2-0"}],
                        },
                    ],
                    "broadcast": "Paramount+",
                },
                {
                    "type": {"abbreviation": "Lightweight"},
                    "status": {
                        "featured": True,
                        "type": {"state": "post", "description": "Final", "completed": True},
                    },
                    "competitors": [
                        {
                            "order": 1,
                            "winner": True,
                            "athlete": {"fullName": "Justin Gaethje"},
                            "records": [{"summary": "26-5-0"}],
                        },
                        {
                            "order": 2,
                            "winner": False,
                            "athlete": {"fullName": "Paddy Pimblett"},
                            "records": [{"summary": "22-3-0"}],
                        },
                    ],
                    "broadcast": "ESPN+ PPV",
                },
            ],
        },
        {
            "id": "600062900",
            "date": "2027-02-10T22:00Z",
            "name": "UFC Fight Night: Brady vs. Bonfim",
            "shortName": "UFC Fight Night",
            "status": {"type": {"description": "Scheduled", "state": "pre"}},
            "venues": [],
            "competitions": [
                {
                    "type": {"abbreviation": "Welterweight"},
                    "status": {"type": {"description": "Scheduled", "state": "pre"}},
                    "competitors": [],
                }
            ],
        },
        {"id": "junk"},
    ]
}

ESPN_NEWS = {
    "articles": [
        {
            "headline": "Volkanovski splits with longtime coach",
            "description": "Australian UFC champion Alexander Volkanovski has parted ways with his coach.",
            "published": "2027-01-02T02:01:43Z",
            "links": {"web": {"href": "https://www.espn.com/mma/story/_/id/1/volkanovski"}},
        },
        {
            "headline": "Second UFC headline",
            "description": "More UFC news.",
            "published": "2027-01-01T10:00:00Z",
            "links": {"web": {"href": "https://www.espn.com/mma/story/_/id/2/second"}},
        },
    ]
}

WWE_RAW_SLUG = "wwe-monday-night-raw-2027-01-04-e8085598c73bd1b1"
WWE_RAW = {
    "id": 217,
    "slug": WWE_RAW_SLUG,
    "promotion": "WWE",
    "title": "Monday Night RAW",
    "event_date": "2027-01-04",
    "time_label": "6:30 PM local",
    "time_context": "As listed by the organizer; not a confirmed broadcast time.",
    "venue": "Frost Bank Center",
    "city": "San Antonio, TX",
    "status": "scheduled",
    "source_url": "https://www.wwe.com/event/monday-night-raw-91",
    "ticket_url": "https://www.ticketmaster.com/event/3A006563B9F88A7E",
    "last_verified_at": "2027-01-02T07:40:04Z",
    "updated_at": "2026-12-04T07:40:02Z",
    "stale": False,
    "url": f"https://smackdownonyou.com/events/{WWE_RAW_SLUG}",
}
WWE_SMACKDOWN = {
    "id": 218,
    "slug": "wwe-friday-night-smackdown-2027-02-08-d7719122b3fb6553",
    "promotion": "WWE",
    "title": "Friday Night SmackDown",
    "event_date": "2027-02-08",
    "venue": "FedExForum",
    "city": "Memphis, TN",
    "status": "scheduled",
    "stale": True,
    "url": "https://smackdownonyou.com/events/wwe-friday-night-smackdown-2027-02-08-d7719122b3fb6553",
}
WWE_EVENTS = {"data": [WWE_RAW, WWE_SMACKDOWN], "meta": {"page": 1, "per_page": 100, "total": 2}}

AEW_DYNASTY_SLUG = "aew-aew-dynasty-2027-02-07-19f7b79466209611"
AEW_DYNASTY = {
    "id": 76,
    "slug": AEW_DYNASTY_SLUG,
    "promotion": "AEW",
    "title": "AEW: Dynasty",
    "event_date": "2027-02-07",
    "time_label": "TBA",
    "venue": "M&S Bank Arena",
    "city": "Liverpool, UK",
    "status": "scheduled",
    "stale": True,
    "url": f"https://smackdownonyou.com/events/{AEW_DYNASTY_SLUG}",
}
AEW_EVENTS = {"data": [AEW_DYNASTY]}

TNA_GENESIS = {
    "id": 244,
    "slug": "tna-genesis-2027-01-29-1fdd276141a609e3",
    "promotion": "TNA",
    "title": "Genesis",
    "event_date": "2027-01-29",
    "time_label": "7:00 PM (Local)",
    "venue": "Curtis Culwell Center",
    "city": "Dallas, TX",
    "status": "scheduled",
    "stale": True,
    "url": "https://smackdownonyou.com/events/tna-genesis-2027-01-29-1fdd276141a609e3",
}
TNA_EVENTS = {"data": [TNA_GENESIS]}

WWE_POSTS = {
    "data": [
        {
            "id": 5399,
            "slug": "wwe-story",
            "title": "WWE Story",
            "dek": "A WWE editorial dek.",
            "published_at": "2027-01-02 18:14:08",
            "category": {"id": 1, "slug": "wwe", "name": "WWE"},
            "url": "https://smackdownonyou.com/stories/wwe-story",
        }
    ]
}
AEW_POSTS = {
    "data": [
        {
            "id": 5400,
            "slug": "aew-story",
            "title": "AEW Story",
            "dek": "An AEW editorial dek.",
            "published_at": "2027-01-02 19:00:00",
            "category": {"id": 2, "slug": "aew", "name": "AEW"},
            "url": "https://smackdownonyou.com/stories/aew-story",
        }
    ]
}
TNA_POSTS = {
    "data": [
        {
            "id": 5401,
            "slug": "tna-story",
            "title": "TNA Story",
            "dek": "A TNA editorial dek.",
            "published_at": "2027-01-02 17:00:00",
            "category": {"id": 3, "slug": "tna", "name": "TNA"},
            "url": "https://smackdownonyou.com/stories/tna-story",
        }
    ]
}

WRESTLER_SEARCH = {
    "data": [
        {
            "id": 260,
            "slug": "el-hijo-del-vikingo",
            "name": "El Hijo del Vikingo",
            "promotion": "AAA",
            "current_promotions": ["AAA"],
            "url": "https://smackdownonyou.com/wrestlers/el-hijo-del-vikingo",
        },
        {
            "id": 2,
            "slug": "roman-reigns",
            "name": "Roman Reigns",
            "promotion": "WWE",
            "current_promotions": ["WWE"],
            "url": "https://smackdownonyou.com/wrestlers/roman-reigns",
        },
        {
            "id": 99,
            "slug": "rhett-titus",
            "name": "Rhett Titus",
            "promotion": "Independent / historical",
            "current_promotions": [],
            "url": "https://smackdownonyou.com/wrestlers/rhett-titus",
        },
    ],
    "meta": {"page": 1, "per_page": 10, "total": 3, "total_pages": 1},
}

WRESTLER_DETAIL = {
    "id": 2,
    "slug": "roman-reigns",
    "name": "Roman Reigns",
    "promotion": "WWE",
    "nickname": "The Tribal Chief",
    "bio": "Roman Reigns rose to prominence in WWE. The archive below is a selected match index, not a career total.",
    "image_url": "https://smackdownonyou.com/assets/images/roman-reigns.webp",
    "source_url": "https://www.wwe.com/superstars/roman-reigns",
    "updated_at": "2026-10-11 09:09:32",
    "url": "https://smackdownonyou.com/wrestlers/roman-reigns",
    "facts": {"Billed From": "Pensacola, Florida", "Billed Height": "6′ 3″", "Status": "Active"},
    "promotions": ["WWE", "FCW", "NXT"],
    "current_promotions": ["WWE"],
    "aliases": ["Leakee", "Roman Reigns"],
    "stats": {"scope": "indexed_matches", "total": 13, "wins": 9, "losses": 4, "draws": 0, "other": 0},
    "matches": [
        {
            "id": 323,
            "match_date": "2026-09-14",
            "event": "",
            "promotion": "WWE",
            "opponents": "Roman Reigns (c) vs Penta | WWE World Heavyweight Championship Title Match",
            "outcome": "",
            "result": "win",
            "source_url": "https://wrestlingprofiles.com/match/1/",
        },
        {
            "id": 84,
            "match_date": "2026-08-02",
            "event": "WWE SummerSlam 2026",
            "promotion": "WWE",
            "opponents": "Roman Reigns (c) vs Seth Rollins | WWE World Heavyweight Championship Title Match",
            "outcome": "",
            "result": "win",
            "source_url": "https://wrestlingprofiles.com/match/2/",
        },
        {
            "id": 85,
            "match_date": "2026-07-01",
            "event": "RAW",
            "promotion": "WWE",
            "opponents": "Roman Reigns vs Solo Sikoa",
            "result": "loss",
            "source_url": "https://wrestlingprofiles.com/match/3/",
        },
    ],
    "matches_meta": {"page": 1, "per_page": 20, "total": 13, "total_pages": 1},
}


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _routes(**overrides):
    routes = {
        "mma/ufc/scoreboard": ESPN_SCOREBOARD,
        "mma/ufc/news": ESPN_NEWS,
        "events?promotion=wwe": WWE_EVENTS,
        "events?promotion=aew": AEW_EVENTS,
        "events?promotion=tna": TNA_EVENTS,
        f"events/{WWE_RAW_SLUG}": {"data": WWE_RAW},
        f"events/{AEW_DYNASTY_SLUG}": {"data": AEW_DYNASTY},
        "posts?category=wwe": WWE_POSTS,
        "posts?category=aew": AEW_POSTS,
        "posts?category=tna": TNA_POSTS,
        "wrestlers?promotion=WWE": WRESTLER_SEARCH,
        "wrestlers?promotion=AEW": {"data": []},
        "wrestlers?promotion=TNA": {"data": []},
        "wrestlers/roman-reigns": {"data": WRESTLER_DETAIL},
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
    assert names == [
        "fight_card",
        "fight_events",
        "fight_news",
        "fight_promotions",
        "fight_status",
        "fight_wrestler",
    ]
    assert all(tool.toolset == "fight-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for needle in (
        "name: fight-desk",
        "kind: standalone",
        "version: 0.1.0",
        "manifest_version: 2",
        "author: Akita Labs",
        "license: MIT",
        "requires_hermes: \">=1.1.0\"",
        "provides_hooks: []",
        "provides_middleware: []",
        "  request_timeout_seconds:",
        "site.web.api.espn.com",
        "smackdownonyou.com",
        "unofficial",
        "boxing-desk",
    ):
        assert needle in text, needle
    cli_names = sorted(
        item.name for item in module.plugin.extensions if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "fight",
        "fight card",
        "fight events",
        "fight news",
        "fight promotions",
        "fight status",
        "fight wrestler",
    ]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "eva fight status" in readme
    assert "boxing-desk" in readme
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()


def test_status_and_promotions_no_network(tmp_path):
    store_mod = submodule("store")

    def fail_fetch(url, headers):
        raise AssertionError(f"status/promotions must not fetch: {url}")

    store = store_mod.FightStore(_services(tmp_path, request_timeout_seconds=9), fetcher=fail_fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "fight-desk"
    assert status["verified"] is True
    assert status["verified_at"] == "2027-01-02"
    assert status["timeout_seconds"] == 9.0
    espn = status["sources"]["espn_ufc"]
    assert espn["base_url"] == "https://site.web.api.espn.com/apis/site/v2/sports/mma/ufc"
    assert "site.api.espn.com" in espn["documented_host"]
    assert "403" in espn["host_note"]
    assert espn["auth"].startswith("none")
    smack = status["sources"]["smackdownonyou"]
    assert smack["unofficial"] is True
    assert smack["openapi_url"] == "https://smackdownonyou.com/api/openapi.json"
    assert status["coverage"]["promotions"] == ["ufc", "wwe", "aew", "tna"]
    assert "boxing-desk" in status["coverage"]["boxing"]
    assert status["limits"]["events"]["limit_max"] == 25
    assert status["limits"]["wrestler"]["limit_max"] == 25
    caveat_blob = " ".join(status["caveats"])
    assert "Cards change" in caveat_blob
    assert "unofficial" in caveat_blob
    assert "no match-card" in caveat_blob
    assert "indexed match sample" in caveat_blob
    assert any("HTTP 403" in item for item in status["verification"])
    assert any("official" in item.lower() for item in status["unverified"])

    fallback = store_mod.FightStore(_services(tmp_path), fetcher=fail_fetch, clock=lambda: NOW)
    assert fallback.status()["timeout_seconds"] == 20.0
    clamped = store_mod.FightStore(
        _services(tmp_path, request_timeout_seconds=999), fetcher=fail_fetch, clock=lambda: NOW
    )
    assert clamped.status()["timeout_seconds"] == 120.0

    promos = store.promotions()
    assert [item["slug"] for item in promos["promotions"]] == ["ufc", "wwe", "aew", "tna"]
    assert promos["promotions"][0]["official_url"] == "https://www.ufc.com"
    assert promos["promotions"][1]["official_url"] == "https://www.wwe.com"
    assert "boxing-desk" in promos["not_covered"][0]["note"]


def test_events_all_default_window_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.events("all")
    assert result["ok"] is True
    assert result["from_date"] == "2027-01-02"
    assert result["to_date"] == "2027-02-01"
    assert result["days"] == 30
    assert result["count"] == 3 and result["total"] == 3
    names = [item["name"] for item in result["events"]]
    assert names == ["Monday Night RAW", "UFC Fight Night: Rodriguez vs. Garcia", "Genesis"]
    assert [item["promotion"] for item in result["events"]] == ["wwe", "ufc", "tna"]
    assert result["sources_queried"] == [
        "espn_ufc",
        "smackdownonyou_wwe",
        "smackdownonyou_aew",
        "smackdownonyou_tna",
    ]
    assert len(calls) == 4
    ufc = result["events"][1]
    assert ufc["promotion"] == "ufc"
    assert ufc["id"] == "600062421"
    assert ufc["date"] == "2027-01-16"
    assert ufc["start_utc"] == "2027-01-16T22:00Z"
    assert ufc["venue"] == "American Airlines Center"
    assert ufc["city"] == "Dallas"
    assert ufc["region"] == "TX"
    assert ufc["country"] == "USA"
    assert ufc["url"] == "https://www.espn.com/mma/fightcenter/_/id/600062421/league/ufc"
    assert ufc["status"] == "Scheduled"
    assert ufc["source"] == "espn"
    wwe = result["events"][0]
    assert wwe["id"] == 217
    assert wwe["slug"] == WWE_RAW_SLUG
    assert wwe["date"] == "2027-01-04"
    assert wwe["time_label"] == "6:30 PM local"
    assert wwe["official_url"] == "https://www.wwe.com/event/monday-night-raw-91"
    assert wwe["ticket_url"].startswith("https://www.ticketmaster.com/")
    assert wwe["stale"] is False
    assert wwe["source"] == "smackdownonyou"
    assert result["events"][2]["stale"] is True

    espn_url, espn_headers = calls[0]
    assert espn_url.startswith("https://site.web.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?")
    query = _q(espn_url)
    assert query["dates"] == ["20270102-20270201"]
    assert query["limit"] == ["1000"]
    assert espn_headers["User-Agent"].startswith("EvaFightDesk/0.1")
    assert espn_headers["Accept"] == "application/json"
    wwe_url = calls[1][0]
    assert wwe_url.startswith("https://smackdownonyou.com/api/v1/events?")
    wq = _q(wwe_url)
    assert wq["promotion"] == ["wwe"]
    assert wq["from"] == ["2027-01-02"]
    assert wq["to"] == ["2027-02-01"]
    assert wq["per_page"] == ["100"]
    assert "q" not in wq


def test_events_filter_window_limit_and_validation(tmp_path):
    store_mod = submodule("store")
    routes = _routes()

    fetch, calls = _fetcher(routes)
    store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    ufc = store.events("ufc", days=60, limit=1)
    assert ufc["count"] == 1 and ufc["total"] == 2
    assert ufc["to_date"] == "2027-03-03"
    assert len(calls) == 1
    assert ufc["events"][0]["name"] == "UFC Fight Night: Rodriguez vs. Garcia"

    all_wide = store.events("all", days=60, limit=2)
    assert all_wide["count"] == 2 and all_wide["total"] == 6
    assert [item["name"] for item in all_wide["events"]] == ["Monday Night RAW", "UFC Fight Night: Rodriguez vs. Garcia"]

    wwe = store.events("wwe", days=45)
    assert [item["name"] for item in wwe["events"]] == ["Monday Night RAW", "Friday Night SmackDown"]

    aew = store.events("aew", from_date="2027-02-01", to_date="2027-02-15")
    assert aew["days"] == 14
    assert aew["count"] == 1 and aew["events"][0]["name"] == "AEW: Dynasty"

    for kwargs, reason in (
        ({"promotion": "bellator"}, "invalid_promotion"),
        ({"from_date": "2027/01/02"}, "invalid_from_date"),
        ({"to_date": "2027-13-01"}, "invalid_to_date"),
        ({"from_date": "2027-02-01", "to_date": "2027-01-01"}, "invalid_date_range"),
        ({"from_date": "2025-01-01", "to_date": "2027-01-01"}, "invalid_date_range"),
        ({"days": 0}, "invalid_days"),
        ({"days": 91}, "invalid_days"),
        ({"days": True}, "invalid_days"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 26}, "invalid_limit"),
    ):
        args = {"promotion": "ufc", "from_date": None, "to_date": None, "days": 30, "limit": 10}
        args.update(kwargs)
        with pytest.raises(store_mod.FightError) as info:
            store.events(**args)
        assert info.value.reason == reason, kwargs
    with pytest.raises(store_mod.FightError) as info:
        store.events("ufc", to_date="2027-02-10", days=999)
    assert info.value.reason == "invalid_days"


def test_card_ufc_by_id_name_and_ambiguity(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.card("ufc", "600062421")
    assert result["ok"] is True
    assert result["promotion"] == "ufc"
    assert result["matches_available"] is True
    assert result["bout_count"] == 2
    event = result["event"]
    assert event["name"] == "UFC Fight Night: Rodriguez vs. Garcia"
    assert event["date"] == "2027-01-16"
    assert event["city"] == "Dallas"
    assert event["country"] == "USA"
    assert event["url"].startswith("https://www.espn.com/mma/")
    assert "featured" in result["note"]
    bouts = result["bouts"]
    assert bouts[0]["order"] == 1
    assert bouts[0]["main_event"] is False
    assert bouts[0]["weight_class"] == "Middleweight"
    assert [f["name"] for f in bouts[0]["fighters"]] == ["Jackson McVey", "Douglas da Lapa"]
    assert [f["record"] for f in bouts[0]["fighters"]] == ["8-2-0", "7-0-0"]
    assert [f["country"] for f in bouts[0]["fighters"]] == ["USA", "Brazil"]
    assert bouts[0]["status"] == "Scheduled"
    assert bouts[0]["state"] == "pre"
    assert bouts[0]["completed"] is False
    assert bouts[0]["result"] is None
    assert bouts[0]["broadcast"] == "Paramount+"
    assert bouts[1]["order"] == 2
    assert bouts[1]["main_event"] is True
    assert bouts[1]["weight_class"] == "Lightweight"
    assert bouts[1]["status"] == "Final"
    assert bouts[1]["completed"] is True
    assert bouts[1]["result"] == "Justin Gaethje"
    assert [f["winner"] for f in bouts[1]["fighters"]] == [True, False]
    assert bouts[1]["broadcast"] == "ESPN+ PPV"
    assert calls[0][0].startswith("https://site.web.api.espn.com/")
    assert _q(calls[0][0])["dates"] == ["20270101-20271231"]

    by_name = store.card("ufc", "Rodriguez")
    assert by_name["event"]["id"] == "600062421"

    with pytest.raises(store_mod.FightError) as info:
        store.card("ufc", "UFC Fight Night")
    assert info.value.reason == "ambiguous_event"
    assert "UFC Fight Night: Rodriguez vs. Garcia" in str(info.value)
    assert "UFC Fight Night: Brady vs. Bonfim" in str(info.value)

    fetch_missing, missing_calls = _fetcher(_routes())
    missing_store = store_mod.FightStore(_services(tmp_path), fetcher=fetch_missing, clock=lambda: NOW)
    with pytest.raises(store_mod.FightError) as info:
        missing_store.card("ufc", "UFC 999")
    assert info.value.reason == "not_found"
    assert "No UFC event matched" in str(info.value)
    scoreboard_calls = [url for url, _ in missing_calls if "scoreboard" in url]
    assert len(scoreboard_calls) == 2
    assert _q(scoreboard_calls[0])["dates"] == ["20270101-20271231"]
    assert _q(scoreboard_calls[1])["dates"] == ["20260101-20261231"]

    for promo, text, reason in (
        ("all", "x", "invalid_promotion"),
        ("wwe", "", "invalid_event"),
        ("wwe", "x" * 161, "invalid_event"),
    ):
        with pytest.raises(store_mod.FightError) as info:
            store.card(promo, text)
        assert info.value.reason == reason


def test_card_wrestling_slug_title_ambiguity_and_no_matches(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    slug_result = store.card("wwe", WWE_RAW_SLUG)
    assert slug_result["ok"] is True
    assert slug_result["promotion"] == "wwe"
    assert slug_result["matched_by"] == "slug"
    assert slug_result["matches_available"] is False
    assert slug_result["bout_count"] == 0 and slug_result["bouts"] == []
    assert "no match card" in slug_result["note"].lower() or "not a match card" in slug_result["note"].lower()
    assert slug_result["event"]["slug"] == WWE_RAW_SLUG
    assert slug_result["event"]["name"] == "Monday Night RAW"
    assert slug_result["event"]["official_url"] == "https://www.wwe.com/event/monday-night-raw-91"
    assert calls[0][0] == f"https://smackdownonyou.com/api/v1/events/{WWE_RAW_SLUG}"

    by_title = store.card("wwe", "Monday Night RAW")
    assert by_title["matched_by"] == "title"
    assert by_title["event"]["slug"] == WWE_RAW_SLUG
    list_calls = [url for url, _ in calls if "/events?" in url]
    assert list_calls
    lq = _q(list_calls[-1])
    assert lq["promotion"] == ["wwe"]
    assert lq["from"] == ["2027-01-02"]
    assert lq["to"] == ["2028-01-02"]
    assert lq["per_page"] == ["100"]
    assert "q" not in lq

    aew = store.card("aew", "Dynasty")
    assert aew["event"]["name"] == "AEW: Dynasty"
    assert aew["event"]["city"] == "Liverpool, UK"
    assert aew["matched_by"] == "slug_token"

    recurring = store.card("wwe", "Night")
    assert recurring["event"]["slug"] == WWE_RAW_SLUG
    assert recurring["matched_by"] == "slug_upcoming"
    assert "earliest upcoming" in recurring["match_note"]
    assert [item["slug"] for item in recurring["candidates"]] == [
        WWE_RAW_SLUG,
        "wwe-friday-night-smackdown-2027-02-08-d7719122b3fb6553",
    ]
    assert recurring["candidates"][1]["name"] == "Friday Night SmackDown"

    subtitle = "Rey Mysterio's Last Time in San Antonio"
    fetch_sub, _ = _fetcher(
        {
            "events?promotion=wwe": {"data": [{**WWE_RAW, "title": subtitle}]},
            f"events/{WWE_RAW_SLUG}": {"data": {**WWE_RAW, "title": subtitle}},
        }
    )
    store_sub = store_mod.FightStore(_services(tmp_path), fetcher=fetch_sub, clock=lambda: NOW)
    slug_token = store_sub.card("wwe", "RAW")
    assert slug_token["event"]["name"] == subtitle
    assert slug_token["event"]["slug"] == WWE_RAW_SLUG
    assert slug_token["matched_by"] == "slug_token"
    assert slug_token["match_note"] is None

    with pytest.raises(store_mod.FightError) as info:
        store.card("wwe", "Nonexistent Show")
    assert info.value.reason == "not_found"


def test_news_ufc_wrestling_and_all_sorting(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    ufc = store.news("ufc", limit=1)
    assert ufc["count"] == 1 and ufc["total"] == 1
    item = ufc["news"][0]
    assert item == {
        "promotion": "ufc",
        "title": "Volkanovski splits with longtime coach",
        "date": "2027-01-02T02:01:43Z",
        "summary_short": "Australian UFC champion Alexander Volkanovski has parted ways with his coach.",
        "url": "https://www.espn.com/mma/story/_/id/1/volkanovski",
        "source": "espn",
    }
    assert _q(calls[0][0])["limit"] == ["1"]

    wwe = store.news("wwe", limit=5)
    assert wwe["count"] == 1
    witem = wwe["news"][0]
    assert witem["promotion"] == "wwe"
    assert witem["title"] == "WWE Story"
    assert witem["date"] == "2027-01-02T18:14:08Z"
    assert witem["summary_short"] == "A WWE editorial dek."
    assert witem["url"] == "https://smackdownonyou.com/stories/wwe-story"
    assert witem["source"] == "smackdownonyou"
    assert witem["category"] == "wwe"
    posts_call = calls[-1][0]
    assert _q(posts_call)["category"] == ["wwe"]
    assert _q(posts_call)["per_page"] == ["5"]

    all_news = store.news("all", limit=4)
    assert all_news["count"] == 4 and all_news["total"] == 5
    assert [item["promotion"] for item in all_news["news"]] == ["aew", "wwe", "tna", "ufc"]
    assert [item["title"] for item in all_news["news"]] == [
        "AEW Story",
        "WWE Story",
        "TNA Story",
        "Volkanovski splits with longtime coach",
    ]
    assert all_news["sources_queried"] == [
        "espn_ufc",
        "smackdownonyou_wwe",
        "smackdownonyou_aew",
        "smackdownonyou_tna",
    ]

    for promo, limit, reason in (("bellator", 8, "invalid_promotion"), ("ufc", 0, "invalid_limit"), ("ufc", 16, "invalid_limit")):
        with pytest.raises(store_mod.FightError) as info:
            store.news(promo, limit=limit)
        assert info.value.reason == reason


def test_news_summary_truncated(tmp_path):
    store_mod = submodule("store")
    long_text = "word " * 120
    payload = {
        "articles": [
            {
                "headline": "Long story",
                "description": long_text,
                "published": "2027-01-02T02:00:00Z",
                "links": {"web": {"href": "https://www.espn.com/mma/story/_/id/3"}},
            },
            {"headline": "", "description": "no title"},
            "junk",
        ]
    }
    fetch, _ = _fetcher({"mma/ufc/news": payload})
    store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.news("ufc")
    assert result["count"] == 1
    summary = result["news"][0]["summary_short"]
    assert summary.endswith("…")
    assert len(summary) == 240


def test_wrestler_query_slug_and_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes())
    store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.wrestler("wwe", query="Roman Reigns", limit=2)
    assert result["ok"] is True
    assert result["matched_by"] == "exact_name"
    assert result["slug"] == "roman-reigns"
    profile = result["wrestler"]
    assert profile["name"] == "Roman Reigns"
    assert profile["promotion"] == "wwe"
    assert profile["legacy_promotion"] == "WWE"
    assert profile["nickname"] == "The Tribal Chief"
    assert profile["profile_url"] == "https://smackdownonyou.com/wrestlers/roman-reigns"
    assert profile["official_url"] == "https://www.wwe.com/superstars/roman-reigns"
    assert profile["current_promotions"] == ["WWE"]
    assert profile["facts"]["Billed Height"] == "6′ 3″"
    assert profile["stats"] == {
        "scope": "indexed_matches",
        "total": 13,
        "wins": 9,
        "losses": 4,
        "draws": 0,
        "other": 0,
    }
    assert profile["matches_total"] == 13
    assert len(profile["recent_matches"]) == 2
    assert profile["recent_matches"][0] == {
        "date": "2026-09-14",
        "event": None,
        "promotion": "WWE",
        "opponents": "Roman Reigns (c) vs Penta | WWE World Heavyweight Championship Title Match",
        "result": "win",
        "url": "https://wrestlingprofiles.com/match/1/",
    }
    assert profile["recent_matches"][1]["event"] == "WWE SummerSlam 2026"
    assert [c["name"] for c in result["candidates"]] == [
        "El Hijo del Vikingo",
        "Roman Reigns",
        "Rhett Titus",
    ]
    assert len(calls) == 2
    search_url = calls[0][0]
    assert search_url.startswith("https://smackdownonyou.com/api/v1/wrestlers?")
    sq = _q(search_url)
    assert sq["promotion"] == ["WWE"]
    assert sq["q"] == ["Roman Reigns"]
    assert sq["per_page"] == ["10"]
    detail_url = calls[1][0]
    assert detail_url.startswith("https://smackdownonyou.com/api/v1/wrestlers/roman-reigns?")
    assert _q(detail_url)["per_page"] == ["2"]

    fetch2, calls2 = _fetcher(_routes())
    store2 = store_mod.FightStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    direct = store2.wrestler("wwe", slug="roman-reigns", limit=1)
    assert direct["matched_by"] == "slug"
    assert len(calls2) == 1
    assert len(direct["wrestler"]["recent_matches"]) == 1
    assert direct["candidates"] == []

    prefix = store2.wrestler("wwe", query="Roman")
    assert prefix["matched_by"] == "name_prefix"
    assert prefix["slug"] == "roman-reigns"

    fetch3, _ = _fetcher(_routes())
    store3 = store_mod.FightStore(_services(tmp_path), fetcher=fetch3, clock=lambda: NOW)
    with pytest.raises(store_mod.FightError) as info:
        store3.wrestler("aew", query="Nobody")
    assert info.value.reason == "not_found"

    for kwargs, reason in (
        ({"promotion": "ufc", "query": "Roman"}, "invalid_promotion"),
        ({"promotion": "wwe"}, "invalid_arguments"),
        ({"promotion": "wwe", "query": "x" * 101}, "invalid_query"),
        ({"promotion": "wwe", "slug": "Bad Slug!"}, "invalid_slug"),
        ({"promotion": "wwe", "slug": "roman-reigns", "limit": 0}, "invalid_limit"),
        ({"promotion": "wwe", "slug": "roman-reigns", "limit": 26}, "invalid_limit"),
    ):
        with pytest.raises(store_mod.FightError) as info:
            store.wrestler(**kwargs)
        assert info.value.reason == reason, kwargs


def test_store_error_mapping_and_bad_shapes(tmp_path):
    store_mod = submodule("store")
    good_routes = _routes()

    cases = (
        ("mma/ufc/scoreboard", 429, b'{"detail": "slow down", "limit": "min"}', {"Retry-After": "30"}, "rate_limited", "rate limited"),
        ("mma/ufc/scoreboard", 404, b"<html>Not Found</html>", None, "not_found", "not found"),
        ("mma/ufc/scoreboard", 400, b'{"detail": "bad params"}', None, "bad_request", "bad params"),
        ("mma/ufc/scoreboard", 500, b'{"detail": "server exploded"}', None, "upstream_error", "server exploded"),
        ("mma/ufc/scoreboard", 401, b'{"detail": "nope"}', None, "auth_failed", "HTTP 401"),
        ("mma/ufc/scoreboard", 403, b'{"detail": "blocked"}', None, "forbidden", "HTTP 403"),
    )
    for marker, code, body, headers, reason, needle in cases:
        routes = dict(good_routes)
        routes[marker] = _http_error("https://example.invalid", code, body, headers)
        fetch, _ = _fetcher(routes)
        store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.FightError) as info:
            store.events("ufc")
        assert info.value.reason == reason, code
        assert info.value.status == code
        assert needle in str(info.value)
        if code == 429:
            assert "Retry-After: 30 seconds" in str(info.value)

    fetch_net, _ = _fetcher({"mma/ufc/scoreboard": RuntimeError("boom")})
    store_net = store_mod.FightStore(_services(tmp_path), fetcher=fetch_net, clock=lambda: NOW)
    with pytest.raises(store_mod.FightError) as info:
        store_net.events("ufc")
    assert info.value.reason == "network"
    assert "RuntimeError" in str(info.value)

    bad_shapes = (
        ("mma/ufc/scoreboard", {"events": "nope"}, lambda s: s.events("ufc")),
        ("mma/ufc/scoreboard", {}, lambda s: s.events("ufc")),
        ("mma/ufc/news", {"articles": "nope"}, lambda s: s.news("ufc")),
        ("events?promotion=wwe", {"data": "nope"}, lambda s: s.events("wwe")),
        ("events/wwe-monday-night-raw-2027-01-04-e8085598c73bd1b1", {"data": []}, lambda s: s.card("wwe", WWE_RAW_SLUG)),
        ("wrestlers/roman-reigns", {"data": {"slug": "x"}}, lambda s: s.wrestler("wwe", slug="roman-reigns")),
        ("wrestlers?promotion=WWE", {"data": "nope"}, lambda s: s.wrestler("wwe", query="Roman")),
        ("posts?category=wwe", {"data": "nope"}, lambda s: s.news("wwe")),
    )
    for marker, payload, call in bad_shapes:
        routes = dict(good_routes)
        routes[marker] = payload
        fetch, _ = _fetcher(routes)
        store = store_mod.FightStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
        with pytest.raises(store_mod.FightError) as info:
            call(store)
        assert info.value.reason == "bad_upstream_response", marker


def test_tool_handlers_return_toolerror_and_pass_params(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise store_mod.FightError("rate limited (HTTP 429)", reason="rate_limited", status=429)

    for name in ("status", "promotions", "events", "card", "news", "wrestler"):
        monkeypatch.setattr(store_mod.FightStore, name, boom)
    calls = (
        ("status", lambda: tools_mod.status(services), ()),
        ("promotions", lambda: tools_mod.promotions(services), ()),
        ("events", lambda: tools_mod.events(services, tools_mod.EventsParams()), ()),
        ("card", lambda: tools_mod.card(services, tools_mod.CardParams(promotion="ufc", event="UFC 336")), ()),
        ("news", lambda: tools_mod.news(services, tools_mod.NewsParams()), ()),
        ("wrestler", lambda: tools_mod.wrestler(services, tools_mod.WrestlerParams(query="Roman")), ()),
    )
    for name, call, _ in calls:
        result = call()
        assert isinstance(result, ToolError), name
        assert "rate limited" in result.message
        assert result.details["reason"] == "rate_limited"
        assert result.details["status"] == 429

    def kaboom(*args, **kwargs):
        raise RuntimeError("unexpected")

    for name in ("status", "promotions", "events", "card", "news", "wrestler"):
        monkeypatch.setattr(store_mod.FightStore, name, kaboom)
    for name, call, _ in calls:
        result = call()
        assert isinstance(result, ToolError), name
        assert name in result.message
        assert result.details["reason"] == "error"

    captured = {}

    def fake_events(self, promotion="all", *, from_date=None, to_date=None, days=30, limit=10):
        captured["args"] = (promotion, from_date, to_date, days, limit)
        return {"ok": True, "captured": True}

    monkeypatch.setattr(store_mod.FightStore, "events", fake_events)
    out = tools_mod.events(
        services,
        tools_mod.EventsParams(promotion="wwe", from_date="2027-01-01", to_date="2027-01-10", days=5, limit=3),
    )
    assert out == {"ok": True, "captured": True}
    assert captured["args"] == ("wwe", "2027-01-01", "2027-01-10", 5, 3)
    assert tools_mod.CardParams(promotion="ufc", event=600062421).event == 600062421

    with pytest.raises(Exception):
        tools_mod.EventsParams(promotion="bellator")
    with pytest.raises(Exception):
        tools_mod.EventsParams(limit=0)
    with pytest.raises(Exception):
        tools_mod.CardParams(promotion="ufc")
    with pytest.raises(Exception):
        tools_mod.WrestlerParams(query="x", extra="nope")


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    routes = {
        "mma/ufc/scoreboard": ESPN_SCOREBOARD,
        "mma/ufc/news": ESPN_NEWS,
        "events?promotion=wwe": WWE_EVENTS,
        "posts?category=wwe": WWE_POSTS,
    }
    fake, calls = _fake_urlopen(routes)
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake)
    store = store_mod.FightStore(
        _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
    )
    result = store.events("ufc")
    assert result["count"] == 1
    url, headers, timeout = calls[0]
    assert url.startswith("https://site.web.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?")
    assert _q(url)["dates"] == ["20270102-20270201"]
    assert headers["user-agent"].startswith("EvaFightDesk/0.1")
    assert headers["accept"] == "application/json"
    assert timeout == 9.0

    news = store.news("wwe", limit=2)
    assert news["count"] == 1
    url, headers, timeout = calls[1]
    assert url.startswith("https://smackdownonyou.com/api/v1/posts?")
    assert _q(url)["category"] == ["wwe"]
    assert timeout == 9.0

    def fresh_store():
        return store_mod.FightStore(
            _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
        )

    def rate_limited(request, timeout=None):
        raise _http_error(
            request.full_url,
            429,
            b'{"detail": "Too many requests", "limit": "min"}',
            {"Retry-After": "45"},
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.FightError) as info:
        fresh_store().events("ufc")
    assert info.value.reason == "rate_limited"
    assert "Retry-After: 45 seconds" in str(info.value)
    assert "Too many requests" in str(info.value)

    def not_found(request, timeout=None):
        raise _http_error(request.full_url, 404, b"<html>404 Not Found</html>")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", not_found)
    with pytest.raises(store_mod.FightError) as info:
        fresh_store().events("ufc")
    assert info.value.reason == "not_found"
    assert "HTTP 404" in str(info.value)

    def server_error(request, timeout=None):
        raise _http_error(request.full_url, 503, b'{"detail": "maintenance"}')

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", server_error)
    with pytest.raises(store_mod.FightError) as info:
        fresh_store().events("ufc")
    assert info.value.reason == "upstream_error"
    assert "maintenance" in str(info.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.FightError) as info:
        fresh_store().news("ufc")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.FightError) as info:
        fresh_store().news("ufc")
    assert info.value.reason == "bad_upstream_response"


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="fight-desk", services=services)
    fake, _calls = _fake_urlopen(_routes())
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake)

    root_cmd = _cli_handler(module, "fight")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva fight status" in root_result.text
    assert "eva boxing" in root_result.text

    status_cmd = _cli_handler(module, "fight status")
    status_result = status_cmd(ctx, {"json": False})
    assert status_result.status == 0
    assert "Fight Desk:" in status_result.text
    assert "site.web.api.espn.com" in status_result.text
    assert "site.api.espn.com returned HTTP 403" in status_result.text
    assert "boxing-desk" in status_result.text
    status_json = status_cmd(ctx, {"json": True})
    assert status_json.status == 0
    parsed = json.loads(status_json.text)
    assert parsed["ok"] is True
    assert parsed["sources"]["smackdownonyou"]["unofficial"] is True

    promos_cmd = _cli_handler(module, "fight promotions")
    promos_result = promos_cmd(ctx, {"json": False})
    assert promos_result.status == 0
    assert "[ufc] UFC" in promos_result.text
    assert "not covered: Boxing" in promos_result.text
    promos_json = promos_cmd(ctx, {"json": True})
    assert json.loads(promos_json.text)["not_covered"][0]["name"] == "Boxing"

    events_cmd = _cli_handler(module, "fight events")
    events_result = events_cmd(
        ctx,
        {
            "promotion": "all",
            "from_date": None,
            "to_date": None,
            "days": 30,
            "limit": 10,
            "json": False,
        },
    )
    assert events_result.status == 0
    assert "Fight events [all]: 3 of 3" in events_result.text
    assert "UFC Fight Night: Rodriguez vs. Garcia" in events_result.text
    assert "Monday Night RAW" in events_result.text
    assert "genesis" in events_result.text.lower()
    events_json = events_cmd(
        ctx,
        {
            "promotion": "ufc",
            "from_date": None,
            "to_date": None,
            "days": 30,
            "limit": 10,
            "json": True,
        },
    )
    assert events_json.status == 0
    assert json.loads(events_json.text)["count"] == 1
    events_bad = events_cmd(
        ctx,
        {
            "promotion": "ufc",
            "from_date": "2027/01/02",
            "to_date": None,
            "days": 30,
            "limit": 10,
            "json": False,
        },
    )
    assert events_bad.status == 1 and events_bad.text.startswith("✗")

    card_cmd = _cli_handler(module, "fight card")
    missing_promo = card_cmd(ctx, {"promotion": None, "event": "UFC 336", "json": False})
    assert missing_promo.status == 1 and missing_promo.text.startswith("✗ --promotion")
    missing_event = card_cmd(ctx, {"promotion": "ufc", "event": None, "json": False})
    assert missing_event.status == 1 and missing_event.text.startswith("✗ --event")
    card_human = card_cmd(ctx, {"promotion": "ufc", "event": "Rodriguez", "json": False})
    assert card_human.status == 0
    assert "UFC Fight Night: Rodriguez vs. Garcia" in card_human.text
    assert "Jackson McVey (8-2-0)" in card_human.text
    assert "winner: Justin Gaethje" in card_human.text
    assert "main event" in card_human.text
    card_json = card_cmd(ctx, {"promotion": "ufc", "event": "600062421", "json": True})
    assert json.loads(card_json.text)["bout_count"] == 2
    wwe_card = card_cmd(ctx, {"promotion": "wwe", "event": WWE_RAW_SLUG, "json": False})
    assert wwe_card.status == 0
    assert "bouts: not provided" in wwe_card.text
    assert "matches_available=false" in wwe_card.text

    news_cmd = _cli_handler(module, "fight news")
    news_human = news_cmd(ctx, {"promotion": "all", "limit": 4, "json": False})
    assert news_human.status == 0
    assert "Fight news [all]: 4 of 5" in news_human.text
    assert "AEW Story" in news_human.text
    news_json = news_cmd(ctx, {"promotion": "wwe", "limit": 5, "json": True})
    assert json.loads(news_json.text)["news"][0]["category"] == "wwe"

    wrestler_cmd = _cli_handler(module, "fight wrestler")
    wrestler_human = wrestler_cmd(
        ctx,
        {"promotion": "wwe", "query": "Roman Reigns", "slug": None, "limit": 2, "json": False},
    )
    assert wrestler_human.status == 0
    assert "Roman Reigns" in wrestler_human.text
    assert "9W-4L-0D" in wrestler_human.text
    assert "WWE SummerSlam 2026" in wrestler_human.text
    wrestler_json = wrestler_cmd(
        ctx,
        {"promotion": "wwe", "query": None, "slug": "roman-reigns", "limit": 1, "json": True},
    )
    assert wrestler_json.status == 0
    assert len(json.loads(wrestler_json.text)["wrestler"]["recent_matches"]) == 1
    wrestler_missing = wrestler_cmd(
        ctx, {"promotion": "wwe", "query": None, "slug": None, "limit": 10, "json": False}
    )
    assert wrestler_missing.status == 1 and wrestler_missing.text.startswith("✗")

    def failed(self, *args, **kwargs):
        raise store_mod.FightError("ESPN UFC scoreboard: rate limited (HTTP 429).", reason="rate_limited")

    monkeypatch.setattr(store_mod.FightStore, "card", failed)
    failed_card = card_cmd(ctx, {"promotion": "ufc", "event": "UFC 336", "json": False})
    assert failed_card.status == 1
    assert failed_card.text.startswith("✗")
    assert "rate limited" in failed_card.text

    monkeypatch.setattr(store_mod.FightStore, "status", failed)
    failed_status = status_cmd(ctx, {"json": False})
    assert failed_status.status == 1 and failed_status.text.startswith("✗")
