"""Poetry Desk: PoetryDB authors, search, random, tool and CLI tests (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from poetry_desk_test_support import load_package, submodule

BASE = "https://poetrydb.org"
USER_AGENT = "Eva Poetry Desk/0.1 (contact@example.invalid)"

POEMS = [
    {
        "title": "Ozymandias",
        "author": "Percy Bysshe Shelley",
        "lines": [
            "I met a traveller from an antique land",
            "",
            "Two vast and trunkless legs of stone",
        ],
        "linecount": "3",
    },
    {
        "title": "I heard a fly buzz when I died",
        "author": "Emily Dickinson",
        "lines": [
            "I heard a fly buzz when I died",
            "",
            "The Stillness in the Room",
        ],
        "linecount": 4,
    },
]

AUTHORS = {
    "authors": [
        "William Wordsworth",
        "Emily Dickinson",
        "Percy Bysshe Shelley",
        "Emily Bronte",
    ]
}


class FakeFetcher:
    """Records requested URLs and returns canned decoded JSON."""

    def __init__(self, handler):
        self.handler = handler
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, url, headers):
        self.urls.append(url)
        self.headers.append(dict(headers))
        return self.handler(url)


class FakeResponse:
    def __init__(self, payload=None, *, body: bytes | None = None, status: int = 200):
        self._body = body if body is not None else json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self, amt: int = -1) -> bytes:
        if amt is None or amt < 0:
            return self._body
        return self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings or None)


def _poem_keys(poem):
    return set(poem)


# -- status ------------------------------------------------------------------


def test_status_reports_source_limits_license_and_caveats(tmp_path):
    store = submodule("store")
    result = store.PoetryStore(_services(tmp_path)).status()
    assert result["ok"] is True
    assert result["plugin"] == "poetry-desk"
    assert result["keyless"] is True
    assert result["provider"] == "PoetryDB"
    assert result["source"] == BASE
    assert result["live_verified"] == "2027-01-02"
    assert result["limits"]["search_default_limit"] == 20
    assert result["limits"]["search_max_limit"] == 50
    assert result["limits"]["authors_max_limit"] == 200
    assert result["limits"]["random_max_count"] == 10
    assert result["limits"]["authors_snapshot"]["count"] == 129
    assert "CC BY 4.0" in result["license"]
    assert "PoetryDB" in result["attribution"]
    assert result["corpus"]["scope"]
    joined = " ".join(result["caveats"]).lower()
    assert "129 authors" in joined
    assert "503" in joined
    assert any("stanza" in value for value in result["corpus"].values())


def test_status_uses_settings_and_clamps(tmp_path):
    store = submodule("store")
    custom = store.PoetryStore(
        _services(tmp_path, request_timeout_seconds=45, default_search_limit=7)
    ).status()
    assert custom["settings"] == {
        "request_timeout_seconds": 45,
        "default_search_limit": 7,
    }
    assert custom["timeout_seconds"] == 45
    clamped = store.PoetryStore(
        _services(tmp_path, request_timeout_seconds=500, default_search_limit=999)
    ).status()
    assert clamped["timeout_seconds"] == 120
    assert clamped["limits"]["search_default_limit"] == 50


# -- authors -----------------------------------------------------------------


def test_authors_filters_sorts_and_limits(tmp_path):
    store = submodule("store")
    fetched = FakeFetcher(lambda url: AUTHORS)
    result = store.PoetryStore(_services(tmp_path), fetcher=fetched).authors(
        query="emily"
    )
    assert fetched.urls == [f"{BASE}/author"]
    assert fetched.headers[0]["User-Agent"] == USER_AGENT
    assert fetched.headers[0]["Accept"] == "application/json"
    assert result["ok"] is True
    assert result["authors"] == ["Emily Bronte", "Emily Dickinson"]
    assert result["count"] == 2 and result["total"] == 2
    assert result["query"] == "emily"
    assert result["limit"] == 200

    limited = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: AUTHORS)
    ).authors(query="emily", limit=1)
    assert limited["authors"] == ["Emily Bronte"]
    assert limited["count"] == 1 and limited["total"] == 2

    all_names = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: AUTHORS)
    ).authors()
    assert all_names["count"] == 4
    assert all_names["authors"][0] == "Emily Bronte"  # casefold sort

    none = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: AUTHORS)
    ).authors(query="nobody")
    assert none["count"] == 0 and none["total"] == 0 and none["authors"] == []


def test_authors_validation_and_bad_shapes(tmp_path):
    store = submodule("store")
    store_obj = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: AUTHORS)
    )
    with pytest.raises(store.PoetryError) as info:
        store_obj.authors(limit=0)
    assert info.value.reason == "invalid_limit"
    with pytest.raises(store.PoetryError) as info:
        store_obj.authors(limit=201)
    assert info.value.reason == "invalid_limit"
    with pytest.raises(store.PoetryError) as info:
        store_obj.authors(query="x" * 201)
    assert info.value.reason == "invalid_argument"

    bad = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: {"authors": "nope"})
    )
    with pytest.raises(store.PoetryError) as info:
        bad.authors()
    assert info.value.reason == "bad_upstream_response"

    missing = store.PoetryStore(
        _services(tmp_path),
        fetcher=FakeFetcher(lambda url: {"status": 404, "reason": "Not found"}),
    )
    with pytest.raises(store.PoetryError) as info:
        missing.authors()
    assert info.value.reason == "not_found"


# -- search ------------------------------------------------------------------


def test_search_author_only_builds_url_and_normalizes(tmp_path):
    store = submodule("store")
    fetched = FakeFetcher(lambda url: POEMS)
    result = store.PoetryStore(_services(tmp_path), fetcher=fetched).search(
        author="Emily Dickinson", limit=5
    )
    assert fetched.urls == [
        f"{BASE}/author,poemcount/Emily%20Dickinson;5/title,author,lines,linecount"
    ]
    assert result["ok"] is True
    assert result["query"] == {"author": "Emily Dickinson", "title": None, "text": None}
    assert result["text_mode"] is None
    assert result["limit"] == 5 and result["count"] == 2
    assert result["limit_reached"] is False
    assert result["source_url"] == fetched.urls[0]
    assert _poem_keys(result["poems"][0]) == {"title", "author", "lines", "linecount"}
    assert result["poems"][0]["linecount"] == 3  # JSON string "3" -> int 3
    assert result["poems"][0]["lines"][1] == ""  # stanza break preserved
    assert result["poems"][1]["linecount"] == 4
    assert "CC BY 4.0" in result["attribution"]


def test_search_title_and_combined_urls(tmp_path):
    store = submodule("store")
    title_fetch = FakeFetcher(lambda url: POEMS[:1])
    titled = store.PoetryStore(_services(tmp_path), fetcher=title_fetch).search(
        title="Ozymandias", limit=2
    )
    assert title_fetch.urls == [
        f"{BASE}/title,poemcount/Ozymandias;2/title,author,lines,linecount"
    ]
    assert titled["count"] == 1

    both_fetch = FakeFetcher(lambda url: POEMS[:1])
    both = store.PoetryStore(_services(tmp_path), fetcher=both_fetch).search(
        author="Emily Dickinson", title="heard", limit=3
    )
    assert both_fetch.urls == [
        f"{BASE}/author,title,poemcount/Emily%20Dickinson;heard;3/"
        "title,author,lines,linecount"
    ]
    assert both["query"] == {
        "author": "Emily Dickinson",
        "title": "heard",
        "text": None,
    }


def test_search_text_uses_word_mode_and_default_limit_setting(tmp_path):
    store = submodule("store")
    fetched = FakeFetcher(lambda url: POEMS)
    result = store.PoetryStore(
        _services(tmp_path, default_search_limit=7), fetcher=fetched
    ).search(text="fly")
    assert fetched.urls == [
        f"{BASE}/lines,poemcount/fly:word;7/title,author,lines,linecount"
    ]
    assert result["text_mode"] == "word"
    assert result["limit"] == 7

    punctuation = FakeFetcher(lambda url: [])
    store.PoetryStore(_services(tmp_path), fetcher=punctuation).search(
        text="don't", limit=1
    )
    assert punctuation.urls == [
        f"{BASE}/lines,poemcount/don%27t:word;1/title,author,lines,linecount"
    ]

    combined = FakeFetcher(lambda url: POEMS[:1])
    store.PoetryStore(_services(tmp_path), fetcher=combined).search(
        author="Emily Dickinson", title="heard", text="fly", limit=2
    )
    assert combined.urls == [
        f"{BASE}/author,title,lines,poemcount/Emily%20Dickinson;heard;fly:word;2/"
        "title,author,lines,linecount"
    ]


def test_search_missing_match_is_empty_result(tmp_path):
    store = submodule("store")
    for envelope in (
        {"status": "404", "reason": "Not found"},
        {"status": 404, "reason": "Not found"},
    ):
        result = store.PoetryStore(
            _services(tmp_path), fetcher=FakeFetcher(lambda url, env=envelope: env)
        ).search(title="Nonexistent Title XYZ")
        assert result["ok"] is True
        assert result["count"] == 0 and result["poems"] == []
        assert result["limit_reached"] is False


def test_search_returns_at_most_limit_and_marks_limit_reached(tmp_path):
    store = submodule("store")
    result = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: POEMS)
    ).search(author="Emily", limit=2)
    assert result["count"] == 2
    assert result["limit_reached"] is True
    assert len(result["poems"]) == 2

    sliced = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: POEMS)
    ).search(author="Emily", limit=1)
    assert sliced["count"] == 1
    assert len(sliced["poems"]) == 1


def test_search_validation(tmp_path):
    store = submodule("store")
    store_obj = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: POEMS)
    )
    for kwargs in ({}, {"author": "  ", "title": ""}, {"text": None}):
        with pytest.raises(store.PoetryError) as info:
            store_obj.search(**kwargs)
        assert info.value.reason == "invalid_query"

    with pytest.raises(store.PoetryError) as info:
        store_obj.search(text="fly buzz")
    assert info.value.reason == "unsupported_text_query"

    for bad_limit in (0, 51, "many", True):
        with pytest.raises(store.PoetryError) as info:
            store_obj.search(title="x", limit=bad_limit)
        assert info.value.reason == "invalid_limit"

    with pytest.raises(store.PoetryError) as info:
        store_obj.search(author="x" * 201)
    assert info.value.reason == "invalid_argument"


def test_search_error_envelopes_and_bad_shape(tmp_path):
    store = submodule("store")
    rejected = store.PoetryStore(
        _services(tmp_path),
        fetcher=FakeFetcher(
            lambda url: {
                "status": "405",
                "reason": "poemcount output field not available",
            }
        ),
    )
    with pytest.raises(store.PoetryError) as info:
        rejected.search(title="x")
    assert info.value.reason == "unsupported_query"

    failed = store.PoetryStore(
        _services(tmp_path),
        fetcher=FakeFetcher(lambda url: {"status": "500", "reason": "boom"}),
    )
    with pytest.raises(store.PoetryError) as info:
        failed.search(title="x")
    assert info.value.reason == "upstream_error"

    bad_shape = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: {"poems": []})
    )
    with pytest.raises(store.PoetryError) as info:
        bad_shape.search(title="x")
    assert info.value.reason == "bad_upstream_response"

    bad_item = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: ["not a poem"])
    )
    with pytest.raises(store.PoetryError) as info:
        bad_item.search(title="x")
    assert info.value.reason == "bad_upstream_response"


def test_normalize_poem_fallbacks():
    store = submodule("store")
    poem = store.normalize_poem(
        {"title": "  Spaced   Title ", "author": "A", "lines": ["one", "", None]}
    )
    assert poem == {
        "title": "Spaced Title",
        "author": "A",
        "lines": ["one", "", ""],
        "linecount": 1,
    }
    with pytest.raises(store.PoetryError) as info:
        store.normalize_poem("nope")
    assert info.value.reason == "bad_upstream_response"


# -- random ------------------------------------------------------------------


def test_random_paths_and_normalization(tmp_path):
    store = submodule("store")
    single = FakeFetcher(lambda url: POEMS[:1])
    result = store.PoetryStore(_services(tmp_path), fetcher=single).random_poems()
    assert single.urls == [f"{BASE}/random/1"]
    assert result["ok"] is True
    assert result["requested"] == 1
    assert result["count"] == 1
    assert result["poems"][0]["title"] == "Ozymandias"
    assert result["poems"][0]["linecount"] == 3
    assert "CC BY 4.0" in result["attribution"]

    three = FakeFetcher(lambda url: POEMS * 2)
    multi = store.PoetryStore(_services(tmp_path), fetcher=three).random_poems(
        count=3
    )
    assert three.urls == [f"{BASE}/random/3"]
    assert multi["requested"] == 3
    assert multi["count"] == 3
    assert len(multi["poems"]) == 3


def test_random_validation_and_errors(tmp_path):
    store = submodule("store")
    store_obj = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: POEMS)
    )
    for bad in (0, 11, 50, "three", True):
        with pytest.raises(store.PoetryError) as info:
            store_obj.random_poems(count=bad)
        assert info.value.reason == "invalid_limit"
        assert "count" in str(info.value)

    missing = store.PoetryStore(
        _services(tmp_path),
        fetcher=FakeFetcher(lambda url: {"status": 404, "reason": "Not found"}),
    )
    with pytest.raises(store.PoetryError) as info:
        missing.random_poems()
    assert info.value.reason == "not_found"

    bad = store.PoetryStore(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: {"title": "x"})
    )
    with pytest.raises(store.PoetryError) as info:
        bad.random_poems()
    assert info.value.reason == "bad_upstream_response"


# -- transport (monkeypatched urlopen) ---------------------------------------


def test_urlopen_success_sets_headers_timeout_and_reads_body(tmp_path, monkeypatch):
    store = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.headers)
        captured["timeout"] = timeout
        return FakeResponse({"authors": ["Ada Lovelace-ish Poet"]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = store.PoetryStore(_services(tmp_path)).authors()
    assert captured["url"] == f"{BASE}/author"
    assert captured["timeout"] == 20.0
    assert USER_AGENT in str(captured["headers"].values())
    assert "Accept" in captured["headers"]
    assert result["authors"] == ["Ada Lovelace-ish Poet"]


def test_fetcher_exception_maps_to_network_error(tmp_path):
    store = submodule("store")

    def boom(url):
        raise ConnectionError("down")

    with pytest.raises(store.PoetryError) as info:
        store.PoetryStore(_services(tmp_path), fetcher=FakeFetcher(boom)).authors()
    assert info.value.reason == "network_error"


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (404, "not_found"),
        (429, "rate_limited"),
        (503, "upstream_unavailable"),
        (418, "http_error"),
    ],
)
def test_urlopen_http_errors_map_to_reasons(tmp_path, monkeypatch, code, reason):
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, code, "err", {}, io.BytesIO(b""))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.PoetryError) as info:
        store.PoetryStore(_services(tmp_path)).authors()
    assert info.value.reason == reason


def test_urlopen_url_error_timeout_invalid_json_and_too_large(tmp_path, monkeypatch):
    store = submodule("store")

    def say(exc):
        def fake(request, timeout=None):
            raise exc
        return fake

    monkeypatch.setattr(
        urllib.request, "urlopen", say(urllib.error.URLError("offline"))
    )
    with pytest.raises(store.PoetryError) as info:
        store.PoetryStore(_services(tmp_path)).authors()
    assert info.value.reason == "network_error"

    monkeypatch.setattr(urllib.request, "urlopen", say(TimeoutError("slow")))
    with pytest.raises(store.PoetryError) as info:
        store.PoetryStore(_services(tmp_path)).authors()
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(body=b"not json"),
    )
    with pytest.raises(store.PoetryError) as info:
        store.PoetryStore(_services(tmp_path)).authors()
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(body=b"x" * 64),
    )
    with pytest.raises(store.PoetryError) as info:
        store.PoetryStore(_services(tmp_path)).authors()
    assert info.value.reason == "response_too_large"


# -- tool handlers -----------------------------------------------------------


def test_tool_handlers_return_toolerror_instead_of_raising(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)

    status = tools.status(services)
    assert isinstance(status, dict) and status["provider"] == "PoetryDB"

    err = tools.search(services, tools.SearchParams())
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "invalid_query"

    err = tools.authors(services, tools.AuthorsParams(limit=999))
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "invalid_limit"

    err = tools.random_poems(services, tools.RandomParams(count=11))
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "invalid_limit"

    # Unexpected failure inside the boundary still returns ToolError, never raises.
    original = tools.PoetryStore

    class Exploding:
        def __init__(self, *_args, **_kwargs):
            raise RuntimeError("kaboom")

    tools.PoetryStore = Exploding
    try:
        err = tools.status(services)
        assert isinstance(err, ToolError)
        assert err.details["reason"] == "internal_error"
    finally:
        tools.PoetryStore = original


def test_tools_and_cli_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if url.endswith("/author"):
            return FakeResponse(AUTHORS)
        if "/random/" in url:
            return FakeResponse(POEMS * 2)
        if "Nonexistent" in url:
            return FakeResponse({"status": "404", "reason": "Not found"})
        return FakeResponse(POEMS)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    services = FakeServices(
        profile_home=tmp_path, settings={"default_search_limit": 4}
    )
    with TestHost(module.plugin, services=services, plugin_id="poetry-desk") as host:
        status = host.call_tool("poetry_status", {})
        assert isinstance(status, dict) and status["ok"] is True

        authors = host.call_tool("poetry_authors", {"query": "emily"})
        assert authors["count"] == 2

        found = host.call_tool("poetry_search", {"author": "Dickinson"})
        assert found["ok"] is True and found["limit"] == 4
        assert found["poems"][0]["linecount"] == 3

        none = host.call_tool("poetry_search", {"title": "Nonexistent"})
        assert none["ok"] is True and none["count"] == 0

        random_result = host.call_tool("poetry_random", {"count": 2})
        assert random_result["count"] == 2

        for bad_args in (
            {"bogus": 1},
            {"limit": "many"},
            {"limit": True},
            {"author": ["not", "a", "string"]},
        ):
            with pytest.raises(ArgumentError):
                host.call_tool("poetry_search", bad_args)

        err = host.call_tool("poetry_search", {})
        assert isinstance(err, ToolError) and err.details["reason"] == "invalid_query"

        # CLI — root help and JSON/text output.
        root = host.run_command("poetry", {})
        assert root.status == 0 and "Usage:" in root.text

        status_json = host.run_command("poetry status", {"json": True})
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["source"] == BASE
        status_text = host.run_command("poetry status", {})
        assert status_text.status == 0
        assert "Poetry Desk" in status_text.text
        assert "CC BY 4.0" in status_text.text

        authors_json = host.run_command(
            "poetry authors", ["--query", "emily", "--limit", "1", "--json"]
        )
        assert authors_json.status == 0
        payload = json.loads(authors_json.text)
        assert payload["count"] == 1 and payload["total"] == 2
        authors_text = host.run_command("poetry authors", ["--query", "emily"])
        assert authors_text.status == 0
        assert "Emily Dickinson" in authors_text.text

        search_json = host.run_command(
            "poetry search",
            ["--author", "Emily Dickinson", "--title", "heard", "--json"],
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 2 and payload["limit"] == 4
        search_text = host.run_command("poetry search", ["--title", "Ozymandias"])
        assert search_text.status == 0
        assert "Ozymandias" in search_text.text
        assert "Percy Bysshe Shelley" in search_text.text

        random_json = host.run_command("poetry random", ["--count", "3", "--json"])
        assert random_json.status == 0
        assert json.loads(random_json.text)["count"] == 3
        random_text = host.run_command("poetry random", {"count": 1})
        assert random_text.status == 0
        assert "Ozymandias" in random_text.text

        no_match = host.run_command(
            "poetry search", ["--title", "Nonexistent", "--json"]
        )
        assert no_match.status == 0
        assert json.loads(no_match.text)["count"] == 0
        no_match_text = host.run_command("poetry search", ["--title", "Nonexistent"])
        assert no_match_text.status == 0
        assert "No poems matched" in no_match_text.text

        # CLI error paths: ✗ prefix, exit 1.
        for args in (
            ["poetry search"],
            ["poetry search", "--text", "two words"],
            ["poetry search", "--title", "x", "--limit", "0"],
            ["poetry authors", "--limit", "500"],
            ["poetry random", "--count", "11"],
        ):
            failed = host.run_command(args[0] if len(args) == 1 else args[0], args[1:])
            assert failed.status == 1 and failed.text.startswith("✗"), args


def test_cli_error_when_upstream_unavailable(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with TestHost(
        module.plugin, services=FakeServices(profile_home=tmp_path), plugin_id="poetry-desk"
    ) as host:
        failed = host.run_command("poetry random", {"json": True})
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "network" in failed.text.lower()

        tools = submodule("tools")
        result = tools.random_poems(
            host.services.to_services(), tools.RandomParams(count=1)
        )
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "network_error"
