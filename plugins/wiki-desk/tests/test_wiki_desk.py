"""Wiki Desk tests: manifest, store normalization, search, on-this-day, tools (offline)."""

from __future__ import annotations

import urllib.parse
from datetime import date

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from wiki_desk_test_support import ROOT, load_package, submodule

EINSTEIN_SUMMARY = {
    "type": "standard",
    "title": "Albert Einstein",
    "description": "German-born theoretical physicist (1879–1955)",
    "extract": (
        "Albert Einstein was a German-born theoretical physicist best known for "
        "developing the theory of relativity."
    ),
    "extract_html": (
        "<p><b>Albert Einstein</b> was a German-born theoretical physicist best "
        "known for developing the theory of relativity.</p>"
    ),
    "thumbnail": {
        "source": "https://thumb.wikimedia.org/wikipedia/commons/thumb/2/28/Einstein.jpg/330px-Einstein.jpg",
        "width": 330,
        "height": 408,
    },
    "pageid": 736,
    "content_urls": {
        "desktop": {"page": "https://en.wikipedia.org/wiki/Albert_Einstein"},
    },
}

MERCURY_SUMMARY = {
    "type": "disambiguation",
    "title": "Mercury",
    "description": "Topics referred to by the same term",
    "extract": (
        "Mercury most commonly refers to:Mercury (planet), the closest planet to "
        "the Sun"
    ),
    "pageid": 18324,
    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Mercury"}},
}

SEARCH_REST_FIXTURE = {
    "pages": [
        {
            "id": 25220,
            "key": "Quantum_computing",
            "title": "Quantum computing",
            "excerpt": (
                'development List of <span class="searchmatch">quantum</span> '
                '<span class="searchmatch">computing</span> journals &amp; more'
            ),
            "description": "Computer hardware technology that uses quantum-mechanical phenomena",
        },
        {
            "id": 25202,
            "key": "Quantum_mechanics",
            "title": "Quantum mechanics",
            "excerpt": "Branch of physics",
            "description": None,
        },
    ],
}

SEARCH_MW_FALLBACK = {
    "batchcomplete": "",
    "query": {
        "searchinfo": {"totalhits": 2},
        "search": [
            {
                "ns": 0,
                "title": "Quantum computing",
                "pageid": 25220,
                "snippet": (
                    'development List of <span class="searchmatch">quantum</span> '
                    "computing &amp; more"
                ),
            }
        ],
    },
}

ONTHISDAY_FIXTURE = {
    "events": [
        {
            "year": 2024,
            "text": (
                "Two aircraft collide on a runway at Haneda Airport in Tokyo, "
                "killing 5 and injuring 18."
            ),
            "pages": [
                {
                    "type": "standard",
                    "title": "2024_Haneda_Airport_runway_collision",
                    "titles": {
                        "canonical": "2024_Haneda_Airport_runway_collision",
                        "normalized": "2024 Haneda Airport runway collision",
                    },
                    "pageid": 75701611,
                },
                {
                    "type": "standard",
                    "title": "Haneda_Airport",
                    "titles": {"normalized": "Haneda Airport"},
                },
            ],
        },
        {"year": 1959, "text": "Luna 1 is launched.", "pages": []},
        {
            "text": "Event without year",
            "pages": [{"title": "Some_Page"}],
        },
    ]
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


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
            "wiki_status",
            "wiki_summary",
            "wiki_search",
            "wiki_on_this_day",
            "wiki_random",
        ]
    )
    for tool in module.plugin.tools:
        assert tool.toolset == "wiki"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: wiki-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/wiki-desk"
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
    assert "default_language:" in text and 'default: "en"' in text
    assert "request_timeout_seconds:" in text
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "wiki",
        "wiki status",
        "wiki summary",
        "wiki search",
        "wiki today",
        "wiki random",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_endpoints_languages_attribution_no_network(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "wiki-desk"
    assert result["keyless"] is True
    assert result["default_language"] == "en"
    for lang in ("en", "fr", "es", "de", "pt", "nl", "ht"):
        assert lang in result["languages"]
    assert result["timeout_seconds"] == 20
    assert result["language_pattern"] == "^[a-z-]{2,12}$"
    assert (
        result["sources"]["summary"]
        == "https://{lang}.wikipedia.org/api/rest_v1/page/summary/{title}"
    )
    assert "search/page" in result["sources"]["search"]
    assert "api.php" in result["sources"]["search_fallback"]
    assert "onthisday/events/{mm}/{dd}" in result["sources"]["on_this_day"]
    assert "feed/onthisday" in result["sources"]["on_this_day_fallback"]
    assert "page/random/summary" in result["sources"]["random"]
    assert result["attribution"]["license"] == "CC BY-SA 4.0"
    assert result["attribution"]["license_url"].endswith("/by-sa/4.0/")
    assert "CC BY-SA 4.0" in result["attribution"]["note"]
    assert "tertiary" in result["attribution"]["note"]
    assert result["verified"] == "2027-01-02"
    assert any("tertiary" in note for note in result["notes"])

    custom = store.status(
        _services(tmp_path, default_language="fr", request_timeout_seconds=45)
    )
    assert custom["default_language"] == "fr"
    assert custom["timeout_seconds"] == 45
    clamped = store.status(_services(tmp_path, request_timeout_seconds=999))
    assert clamped["timeout_seconds"] == 120
    floored = store.status(_services(tmp_path, request_timeout_seconds=1))
    assert floored["timeout_seconds"] == 5


# ── summary ───────────────────────────────────────────────────────────────────


def test_summary_normalizes_and_encodes_title(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("page/summary/Albert_Einstein", EINSTEIN_SUMMARY)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.summary(_services(tmp_path), "Albert Einstein")
    assert result["ok"] is True
    assert result["service"] == "summary"
    assert result["title"] == "Albert Einstein"
    assert result["description"] == "German-born theoretical physicist (1879–1955)"
    assert result["extract"].startswith("Albert Einstein was")
    assert result["url"] == "https://en.wikipedia.org/wiki/Albert_Einstein"
    assert result["lang"] == "en"
    assert result["type"] == "standard"
    assert result["pageid"] == 736
    assert result["thumbnail"] == {
        "source": EINSTEIN_SUMMARY["thumbnail"]["source"],
        "width": 330,
        "height": 408,
    }
    assert "extract_html" not in result
    assert result["attribution"]["license"] == "CC BY-SA 4.0"
    assert result["attribution"]["source_url"] == result["url"]
    assert "tertiary" in result["attribution"]["note"]
    assert fake.calls[0]["url"] == (
        "https://en.wikipedia.org/api/rest_v1/page/summary/Albert_Einstein"
    )
    assert fake.calls[0]["timeout"] == 20

    # Underscores in input are not doubled.
    store.summary(_services(tmp_path), "Albert_Einstein")
    assert fake.calls[-1]["url"].endswith("/page/summary/Albert_Einstein")


def test_summary_title_encoding_html_and_minimal_fields(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                "page/summary/C%2B%2B",
                {"type": "standard", "title": "C++", "extract": "C++ is a language."},
            ),
            (
                "page/summary/%C3%8Ele-de-France",
                {
                    "type": "standard",
                    "title": "Île-de-France",
                    "extract": "Region of France.",
                },
            ),
            (
                "page/summary/AC%2FDC",
                {"type": "standard", "title": "AC/DC", "extract": "Rock band."},
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    plus = store.summary(services, "  C++  ")
    assert plus["description"] is None
    assert plus["thumbnail"] is None
    assert plus["pageid"] is None
    assert plus["url"] == "https://en.wikipedia.org/wiki/C%2B%2B"
    assert fake.calls[0]["url"].endswith("/page/summary/C%2B%2B")
    assert fake.calls[0]["url"].startswith("https://en.wikipedia.org/")

    ile = store.summary(services, "Île-de-France", lang="fr")
    assert ile["lang"] == "fr"
    assert ile["url"] == "https://fr.wikipedia.org/wiki/%C3%8Ele-de-France"
    assert fake.calls[1]["url"].startswith(
        "https://fr.wikipedia.org/api/rest_v1/page/summary/"
    )
    assert fake.calls[1]["url"].endswith("/%C3%8Ele-de-France")
    assert _query(fake.calls[1]["url"]) == {}

    acdc = store.summary(services, "AC/DC")
    assert acdc["url"] == "https://en.wikipedia.org/wiki/AC%2FDC"
    assert fake.calls[2]["url"].endswith("/page/summary/AC%2FDC")

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("page/summary/Albert_Einstein", EINSTEIN_SUMMARY)])
    )
    with_html = store.summary(services, "Albert Einstein", include_html=True)
    assert with_html["extract_html"] == EINSTEIN_SUMMARY["extract_html"]


def test_summary_disambiguation_note(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("page/summary/Mercury", MERCURY_SUMMARY)])
    )
    result = store.summary(_services(tmp_path), "Mercury")
    assert result["type"] == "disambiguation"
    assert "disambiguation" in result["note"].lower()
    assert "wiki_search" in result["note"]
    assert result["url"] == "https://en.wikipedia.org/wiki/Mercury"


def test_summary_not_found_and_resolve_fallback(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    missing = store.WikiError(
        "Wikipedia request failed (HTTP 404): Not Found",
        reason="not_found",
        status=404,
    )

    direct = FakeFetcher([("page/summary/Missing_Page", missing)])
    monkeypatch.setattr(store, "fetch_json", direct)
    with pytest.raises(store.WikiError) as info:
        store.summary(services, "Missing Page", resolve=False)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert len(direct.calls) == 1

    error = tools.handle_summary(
        services, tools.SummaryParams(title="Missing Page", resolve=False)
    )
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "not_found"
    assert error.details["status"] == 404
    assert "Missing Page" in error.message

    resolving = FakeFetcher(
        [
            ("page/summary/Albert_Einstein", EINSTEIN_SUMMARY),
            (
                "w/rest.php/v1/search/page",
                {
                    "pages": [
                        {
                            "id": 736,
                            "title": "Albert Einstein",
                            "excerpt": "Physicist",
                            "description": "Physicist",
                        }
                    ]
                },
            ),
            ("page/summary/Missing_Page", missing),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", resolving)
    result = store.summary(services, "Missing Page")
    assert result["title"] == "Albert Einstein"
    assert result["resolved_from"] == "Missing Page"
    urls = [call["url"] for call in resolving.calls]
    assert urls[0].endswith("/page/summary/Missing_Page")
    assert "w/rest.php/v1/search/page?q=Missing+Page&limit=1" in urls[1]
    assert urls[2].endswith("/page/summary/Albert_Einstein")

    empty = FakeFetcher(
        [
            ("w/rest.php/v1/search/page", {"pages": []}),
            ("page/summary/Nothing_Here", missing),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", empty)
    no_match = tools.handle_summary(services, tools.SummaryParams(title="Nothing Here"))
    assert isinstance(no_match, ToolError)
    assert no_match.details["reason"] == "not_found"


def test_summary_validation_language_and_title(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    for bad_title in ("", "   ", "x" * 301):
        error = tools.handle_summary(services, tools.SummaryParams(title=bad_title))
        assert isinstance(error, ToolError), bad_title
        assert error.details["reason"] == "invalid_title", bad_title
    for bad_lang in ("EN", "e", "en_us", "en--x", "-en", "en-", "abcdefghijklm"):
        error = tools.handle_summary(
            services, tools.SummaryParams(title="Albert Einstein", lang=bad_lang)
        )
        assert isinstance(error, ToolError), bad_lang
        assert error.details["reason"] == "invalid_language", bad_lang
    store = submodule("store")
    with pytest.raises(store.WikiError) as info:
        store.summary(services, 123)
    assert info.value.reason == "invalid_title"


def test_summary_accepts_multipart_language_code(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                "zh-yue.wikipedia.org/api/rest_v1/page/summary/Test",
                {"type": "standard", "title": "Test", "extract": "Test page."},
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.summary(_services(tmp_path), "Test", lang="zh-yue")
    assert result["lang"] == "zh-yue"
    assert result["url"] == "https://zh-yue.wikipedia.org/wiki/Test"
    assert fake.calls[0]["url"].startswith("https://zh-yue.wikipedia.org/")


# ── search ────────────────────────────────────────────────────────────────────


def test_search_normalizes_results_and_params(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("w/rest.php/v1/search/page", SEARCH_REST_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "quantum computing", limit=2)
    assert result["ok"] is True
    assert result["service"] == "search"
    assert result["lang"] == "en"
    assert result["query"] == "quantum computing"
    assert result["limit"] == 2
    assert result["count"] == 2
    assert result["source"] == "wikipedia-rest-search"
    first, second = result["results"]
    assert first["title"] == "Quantum computing"
    assert first["description"] == (
        "Computer hardware technology that uses quantum-mechanical phenomena"
    )
    assert first["excerpt"] == "development List of quantum computing journals & more"
    assert first["url"] == "https://en.wikipedia.org/wiki/Quantum_computing"
    assert first["pageid"] == 25220
    assert second["title"] == "Quantum mechanics"
    assert second["description"] is None
    assert second["pageid"] == 25202
    assert result["attribution"]["license"] == "CC BY-SA 4.0"
    assert result["request_url"].startswith(
        "https://en.wikipedia.org/w/rest.php/v1/search/page?"
    )
    assert _query(fake.calls[0]["url"]) == {
        "q": ["quantum computing"],
        "limit": ["2"],
    }

    one = store.search(_services(tmp_path), "quantum computing", limit=1)
    assert one["count"] == 1 and len(one["results"]) == 1
    assert _query(fake.calls[-1]["url"]) == {
        "q": ["quantum computing"],
        "limit": ["1"],
    }

    fr_fake = FakeFetcher(
        [
            (
                "fr.wikipedia.org/w/rest.php/v1/search/page",
                {
                    "pages": [
                        {
                            "id": 681159,
                            "title": "Paris",
                            "excerpt": "Capitale de la France",
                            "description": "capitale de la France",
                        }
                    ]
                },
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fr_fake)
    fr = store.search(_services(tmp_path), "Paris", lang="fr", limit=3)
    assert fr["lang"] == "fr"
    assert fr["results"][0]["url"] == "https://fr.wikipedia.org/wiki/Paris"
    assert fr_fake.calls[0]["url"].startswith(
        "https://fr.wikipedia.org/w/rest.php/v1/search/page?"
    )


def test_search_mediawiki_fallback_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    degraded = store.WikiError(
        "Wikipedia request failed (HTTP 503): Service Unavailable",
        reason="http_error",
        status=503,
    )
    fake = FakeFetcher(
        [
            ("w/api.php?", SEARCH_MW_FALLBACK),
            ("w/rest.php/v1/search/page", degraded),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(services, "quantum computing", limit=2)
    assert result["source"] == "mediawiki-api"
    assert result["total_hits"] == 2
    assert result["count"] == 1
    item = result["results"][0]
    assert item["title"] == "Quantum computing"
    assert item["description"] is None
    assert item["excerpt"] == "development List of quantum computing & more"
    assert item["pageid"] == 25220
    assert item["url"] == "https://en.wikipedia.org/wiki/Quantum_computing"
    assert result["request_url"].startswith("https://en.wikipedia.org/w/api.php?")
    params = _query(fake.calls[1]["url"])
    assert params == {
        "action": ["query"],
        "list": ["search"],
        "srsearch": ["quantum computing"],
        "format": ["json"],
        "srlimit": ["2"],
        "utf8": ["1"],
    }

    both_bad = FakeFetcher(
        [
            ("w/api.php?", store.WikiError("api down", reason="http_error", status=500)),
            ("w/rest.php/v1/search/page", degraded),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", both_bad)
    error = tools.handle_search(services, tools.SearchParams(query="quantum"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "http_error"
    assert error.details["status"] == 503
    assert len(both_bad.calls) == 2

    network = FakeFetcher(
        [
            (
                "w/rest.php/v1/search/page",
                store.WikiError("network down", reason="network_error"),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", network)
    with pytest.raises(store.WikiError) as info:
        store.search(services, "quantum")
    assert info.value.reason == "network_error"
    assert len(network.calls) == 1


def test_search_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for bad_query in ("", "   ", "q" * 301):
        error = tools.handle_search(services, tools.SearchParams(query=bad_query))
        assert isinstance(error, ToolError), bad_query
        assert error.details["reason"] == "invalid_query", bad_query
    for bad_limit in (0, 21, -1):
        error = tools.handle_search(
            services, tools.SearchParams(query="x", limit=bad_limit)
        )
        assert isinstance(error, ToolError), bad_limit
        assert error.details["reason"] == "invalid_limit", bad_limit
    error = tools.handle_search(services, tools.SearchParams(query="x", lang="EN"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_language"
    for bad in (True, 2.5, "ten"):
        with pytest.raises(store.WikiError) as info:
            store.search(services, "x", limit=bad)
        assert info.value.reason == "invalid_limit"
    with pytest.raises(store.WikiError) as info:
        store.search(services, 123)
    assert info.value.reason == "invalid_query"

    empty = FakeFetcher([("w/rest.php/v1/search/page", {"pages": []})])
    monkeypatch.setattr(store, "fetch_json", empty)
    result = store.search(services, "nothing matches")
    assert result["count"] == 0
    assert "no wikipedia search results" in result["note"].lower()


# ── on this day ───────────────────────────────────────────────────────────────


def test_on_this_day_normalizes_and_defaults_today(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    fake = FakeFetcher(
        [
            (
                "api.wikimedia.org/feed/v1/wikipedia/en/onthisday/events/01/02",
                ONTHISDAY_FIXTURE,
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.on_this_day(_services(tmp_path))
    assert result["ok"] is True
    assert result["service"] == "on_this_day"
    assert result["lang"] == "en"
    assert result["month"] == 1 and result["day"] == 2
    assert result["date"] == "01-02"
    assert result["defaulted_to_today"] is True
    assert result["source"] == "wikimedia-feed"
    assert result["count"] == 3
    first = result["events"][0]
    assert first["year"] == 2024
    assert first["text"].startswith("Two aircraft collide")
    assert first["pages"] == [
        {
            "title": "2024 Haneda Airport runway collision",
            "url": "https://en.wikipedia.org/wiki/2024_Haneda_Airport_runway_collision",
        },
        {
            "title": "Haneda Airport",
            "url": "https://en.wikipedia.org/wiki/Haneda_Airport",
        },
    ]
    assert result["events"][1]["year"] == 1959
    assert result["events"][1]["pages"] == []
    assert result["events"][2]["year"] is None
    assert result["events"][2]["pages"][0]["title"] == "Some Page"
    assert result["attribution"]["license"] == "CC BY-SA 4.0"
    assert result["request_url"] == (
        "https://api.wikimedia.org/feed/v1/wikipedia/en/onthisday/events/01/02"
    )
    assert fake.calls[0]["url"] == result["request_url"]
    assert fake.calls[0]["timeout"] == 20

    explicit = FakeFetcher(
        [
            (
                "api.wikimedia.org/feed/v1/wikipedia/fr/onthisday/events/12/31",
                {"events": []},
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", explicit)
    fr = store.on_this_day(_services(tmp_path), month=12, day=31, lang="fr")
    assert fr["lang"] == "fr"
    assert fr["date"] == "12-31"
    assert fr["defaulted_to_today"] is False
    assert fr["count"] == 0
    assert "No on-this-day events" in fr["note"]
    assert "/fr/onthisday/events/12/31" in explicit.calls[0]["url"]


def test_on_this_day_fallback_and_unsupported_language(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    unavailable = store.WikiError(
        "Wikipedia request failed (HTTP 503): Service Unavailable",
        reason="http_error",
        status=503,
    )
    fake = FakeFetcher(
        [
            (
                "api.wikimedia.org/feed/v1/wikipedia/en/onthisday/events/01/02",
                unavailable,
            ),
            (
                "en.wikipedia.org/api/rest_v1/feed/onthisday/events/01/02",
                ONTHISDAY_FIXTURE,
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.on_this_day(services, month=1, day=2)
    assert result["source"] == "wikipedia-rest-feed"
    assert result["request_url"] == (
        "https://en.wikipedia.org/api/rest_v1/feed/onthisday/events/01/02"
    )
    assert (
        result["events"][0]["pages"][0]["title"]
        == "2024 Haneda Airport runway collision"
    )
    assert len(fake.calls) == 2

    unsupported = store.WikiError(
        "Wikipedia request failed (HTTP 404): The language you have requested is "
        "not yet supported.",
        reason="not_found",
        status=404,
    )
    both = FakeFetcher(
        [
            (
                "api.wikimedia.org/feed/v1/wikipedia/ht/onthisday/events/01/02",
                unsupported,
            ),
            (
                "ht.wikipedia.org/api/rest_v1/feed/onthisday/events/01/02",
                unsupported,
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", both)
    error = tools.handle_on_this_day(
        services, tools.TodayParams(month=1, day=2, lang="ht")
    )
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "not_found"
    assert error.details["status"] == 404
    assert "not yet supported" in error.message
    assert len(both.calls) == 2


def test_on_this_day_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for kwargs in (
        {"month": 1},
        {"day": 2},
        {"month": 0, "day": 1},
        {"month": 13, "day": 1},
        {"month": 1, "day": 0},
        {"month": 1, "day": 32},
        {"month": 2, "day": 30},
        {"month": 4, "day": 31},
    ):
        error = tools.handle_on_this_day(services, tools.TodayParams(**kwargs))
        assert isinstance(error, ToolError), kwargs
        assert error.details["reason"] == "invalid_date", kwargs
    for kwargs in ({"month": True, "day": 1}, {"month": 1.5, "day": 1}):
        with pytest.raises(store.WikiError) as info:
            store.on_this_day(services, **kwargs)
        assert info.value.reason == "invalid_date"

    leap = FakeFetcher(
        [
            (
                "api.wikimedia.org/feed/v1/wikipedia/en/onthisday/events/02/29",
                {"events": []},
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", leap)
    result = store.on_this_day(services, month=2, day=29)
    assert result["date"] == "02-29"
    assert "/events/02/29" in leap.calls[0]["url"]


# ── random + tool boundary ────────────────────────────────────────────────────


def test_random_page(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("page/random/summary", EINSTEIN_SUMMARY)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.random_page(_services(tmp_path))
    assert result["service"] == "random"
    assert result["title"] == "Albert Einstein"
    assert result["attribution"]["license"] == "CC BY-SA 4.0"
    assert fake.calls[0]["url"] == (
        "https://en.wikipedia.org/api/rest_v1/page/random/summary"
    )
    assert fake.calls[0]["timeout"] == 20

    fr_fake = FakeFetcher(
        [
            (
                "fr.wikipedia.org/api/rest_v1/page/random/summary",
                {"type": "standard", "title": "Paris", "extract": "Capitale."},
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fr_fake)
    fr = store.random_page(_services(tmp_path), lang="fr")
    assert fr["lang"] == "fr"
    assert fr["service"] == "random"
    assert fr["url"] == "https://fr.wikipedia.org/wiki/Paris"


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_summary(services, tools.SummaryParams(title="Albert Einstein")),
        tools.handle_search(services, tools.SearchParams(query="quantum")),
        tools.handle_on_this_day(services, tools.TodayParams(month=1, day=2)),
        tools.handle_random(services, tools.RandomParams()),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    bad_status = tools.handle_status(_services(tmp_path, default_language="EN"))
    assert isinstance(bad_status, ToolError)
    assert bad_status.details["reason"] == "invalid_language"


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("page/summary/Albert_Einstein", EINSTEIN_SUMMARY),
            (
                "page/summary/C%2B%2B",
                {"type": "standard", "title": "C++", "extract": "A language."},
            ),
            ("w/rest.php/v1/search/page", SEARCH_REST_FIXTURE),
            (
                "api.wikimedia.org/feed/v1/wikipedia/en/onthisday/events/01/02",
                ONTHISDAY_FIXTURE,
            ),
            (
                "page/random/summary",
                {
                    "type": "standard",
                    "title": "Yellow-whiskered greenbul",
                    "extract": "A bird.",
                },
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="wiki-desk") as host:
        status = host.call_tool("wiki_status", {})
        assert status["keyless"] is True
        summary = host.call_tool(
            "wiki_summary", {"title": "Albert Einstein", "include_html": True}
        )
        assert summary["title"] == "Albert Einstein"
        assert summary["extract_html"] == EINSTEIN_SUMMARY["extract_html"]
        encoded = host.call_tool("wiki_summary", {"title": "C++"})
        assert encoded["url"] == "https://en.wikipedia.org/wiki/C%2B%2B"
        found = host.call_tool(
            "wiki_search", {"query": "quantum computing", "limit": 2}
        )
        assert found["count"] == 2
        today = host.call_tool("wiki_on_this_day", {"month": 1, "day": 2})
        assert today["count"] == 3
        rnd = host.call_tool("wiki_random", {})
        assert rnd["service"] == "random"
        tool_error = host.call_tool(
            "wiki_search", {"query": "quantum", "limit": 99}
        )
        assert isinstance(tool_error, ToolError)
        assert tool_error.details["reason"] == "invalid_limit"
        with pytest.raises(ArgumentError):
            host.call_tool("wiki_search", {"query": "x", "limit": "10"})
        with pytest.raises(ArgumentError):
            host.call_tool("wiki_summary", {"title": 123})
        with pytest.raises(ArgumentError):
            host.call_tool("wiki_random", {"bogus": True})
