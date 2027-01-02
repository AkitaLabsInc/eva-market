"""Word Desk tests: manifest, status, define, related, suggest (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from word_desk_test_support import ROOT, load_package, submodule

DICT_SERENDIPITY = [
    {
        "word": "serendipity",
        "phonetic": "/ˌsɛɹ.ənˈdɪp.ɪ.ti/",
        "phonetics": [
            {"text": "/ˌsɛɹ.ənˈdɪp.ɪ.ti/", "audio": "", "tags": ["UK"]},
            {
                "audio": "https://api.dictionaryapi.dev/media/pronunciations/en/En-uk-serendipity.ogg.mp3",
                "sourceUrl": "https://commons.wikimedia.org/wiki/File:En-uk-serendipity.ogg",
                "tags": ["London"],
            },
        ],
        "meanings": [
            {
                "partOfSpeech": "noun",
                "definitions": [
                    {
                        "definition": "An unsought, unintended, and/or unexpected discovery.",
                        "example": "Finding that book was pure serendipity.",
                        "synonyms": ["fortuity"],
                        "antonyms": [],
                    },
                    {
                        "definition": "The occurrence of events by chance in a happy way.",
                        "synonyms": [],
                    },
                ],
                "synonyms": ["happy accident"],
                "antonyms": [],
            }
        ],
        "license": {
            "name": "CC BY-SA 4.0",
            "url": "https://creativecommons.org/licenses/by-sa/4.0/",
        },
        "sourceUrls": ["https://en.wiktionary.org/wiki/serendipity"],
    }
]
DICT_MULTI = [
    {
        "word": "happy",
        "phonetic": "/ˈhæpi/",
        "phonetics": [{"audio": ""}, {"audio": "https://audio.invalid/happy.mp3"}],
        "meanings": [
            {
                "partOfSpeech": "adjective",
                "definitions": [
                    {
                        "definition": "Feeling pleasure.",
                        "example": "She was happy.",
                        "synonyms": ["glad", "glad", "joyful"],
                    },
                    {"definition": "Willing.", "synonyms": ["content"]},
                    {"definition": "Fortunate.", "synonyms": ["lucky"]},
                    {"definition": "Fourth definition."},
                ],
                "synonyms": ["cheerful"],
            },
            {"partOfSpeech": "noun", "definitions": [{"definition": "A happy person."}]},
        ],
        "sourceUrls": [
            "https://en.wiktionary.org/wiki/happy#English",
            "https://en.wiktionary.org/wiki/happy#English",
        ],
    },
    {
        "word": "happy",
        "phonetics": [{"text": "/ˈhæpi/"}],
        "meanings": [
            {
                "partOfSpeech": "adjective",
                "definitions": [{"definition": "Fifth adjective across entries."}],
            },
            {"partOfSpeech": "verb", "definitions": [{"definition": "To make happy."}]},
        ],
        "sourceUrls": ["https://example.invalid/happy"],
    },
]
DATAMUSE_SYN = [
    {"word": "blessed", "score": 1001},
    {"word": "blissful", "score": 1000},
    {"word": "bright", "score": 999},
]
DATAMUSE_RHYMES = [{"word": "door hinge", "score": 6, "numSyllables": 2}]
DATAMUSE_SUGGEST = [
    {"word": "serenity", "score": 224065},
    {"word": "serene", "score": 206073},
    {"word": "serendipity", "score": 175074},
]


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("DATAMUSE_API_KEY", raising=False)


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="word-desk",
    )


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
                if callable(payload):
                    payload = payload(url)
                if isinstance(payload, BaseException):
                    raise payload
                return payload
        raise AssertionError(f"unexpected request: {url}")


class FakeResponse:
    def __init__(self, body, status=200):
        self._body = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.status = status

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, store, responder):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(
            {
                "url": request.full_url,
                "method": request.get_method(),
                "headers": {k.lower(): v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        result = responder(request, timeout)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    return calls


def _http_error(url, status, body=b"", headers=None):
    return urllib.error.HTTPError(url, status, "error", headers or {}, io.BytesIO(body))


def _router(url, timeout=20):
    if "/api/v2/entries/en/" in url:
        word = url.rsplit("/", 1)[-1]
        if word == "serendipity":
            return DICT_SERENDIPITY
        if word == "happy":
            return DICT_MULTI
        raise submodule("store").WordError(
            f"No definitions found for {word!r} in the Free Dictionary API (HTTP 404).",
            reason="not_found",
            status=404,
        )
    if "/words" in url:
        query = _query(url)
        if query.get("rel_syn") == ["happy"]:
            return DATAMUSE_SYN
        if query.get("rel_rhy") == ["orange"]:
            return DATAMUSE_RHYMES
        if query.get("rel_ant") == ["happy"]:
            return [{"word": "sad", "score": 32055}]
        if query.get("ml") == ["serendipity"]:
            return [{"word": "luck", "score": 31365}]
        return []
    if "/sug" in url:
        if _query(url).get("s") == ["seren"]:
            return DATAMUSE_SUGGEST
        return []
    raise AssertionError(f"unexpected request: {url}")


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["word_define", "word_related", "word_status", "word_suggest"]
    for tool in module.plugin.tools:
        assert tool.toolset == "word"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: word-desk" in text
    assert "label: Word Desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/word-desk" in text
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
    assert "api.dictionaryapi.dev" in text
    assert "api.datamuse.com" in text
    assert "2027-02-01" in text
    assert "no telemetry" in text.lower()
    assert "not authoritative" in text.lower()
    assert "no offensive-content filtering" in text.lower()
    assert "tags:" in text

    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert cli_names == {
        "word",
        "word status",
        "word define",
        "word related",
        "word suggest",
    }
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / ".gitignore").is_file()


# ── status ────────────────────────────────────────────────────────────────────


def test_status_sources_limits_caveats_and_no_network(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)

    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "word-desk"
    assert result["keyless"] is True
    sources = result["sources"]
    assert sources["dictionary"]["name"] == "Free Dictionary API"
    assert sources["dictionary"]["api_base"] == "https://api.dictionaryapi.dev/api/v2/entries/en/{word}"
    assert sources["dictionary"]["docs_url"] == "https://dictionaryapi.dev/"
    assert sources["dictionary"]["keyless"] is True
    assert sources["datamuse"]["name"] == "Datamuse API"
    assert sources["datamuse"]["api_base"] == "https://api.datamuse.com"
    assert sources["datamuse"]["docs_url"] == "https://www.datamuse.com/api/"
    assert sources["datamuse"]["key_required_from"] == "2027-02-01"
    assert "2027-02-01" in sources["datamuse"]["rate_limits"]
    assert "100,000" in sources["datamuse"]["rate_limits"]
    assert result["timeout_seconds"] == 20
    limits = result["limits"]
    assert limits["define_default_limit"] == 3 and limits["define_max_limit"] == 10
    assert limits["related_default_limit"] == 10 and limits["related_max_limit"] == 20
    assert limits["suggest_default_limit"] == 5 and limits["suggest_max_limit"] == 10
    assert limits["relations"] == ["synonyms", "antonyms", "rhymes", "means_like"]
    assert "dictionaryapi.dev" in result["attribution"]
    assert "datamuse.com" in result["attribution"]
    caveats = " ".join(result["caveats"]).lower()
    assert "not authoritative" in caveats
    assert "no offensive-content filtering" in caveats
    assert "does not filter" in caveats
    assert "2027-02-01" in caveats
    assert "100,000" in caveats
    assert "rank" in caveats
    assert result["verified"] == "2027-01-02"
    notes = " ".join(result["verified_notes"])
    assert "entries/en/serendipity" in notes and "entries/en/happy" in notes
    assert "zzzznotawordxyz" in notes and "404" in notes
    assert "rel_syn=happy" in notes and "rel_rhy=orange" in notes
    assert "door hinge" in notes
    assert "sug?s=seren" in notes
    assert "100,000 requests/day" in notes
    assert any("urllib" in note for note in result["notes"])
    assert any("no offensive-content filtering" in note.lower() for note in result["notes"])

    assert store.status(_services(tmp_path, request_timeout_seconds=45))["timeout_seconds"] == 45
    assert store.status(_services(tmp_path, request_timeout_seconds=999))["timeout_seconds"] == 120
    assert store.status(_services(tmp_path, request_timeout_seconds=1))["timeout_seconds"] == 5
    assert store.status(_services(tmp_path, request_timeout_seconds="bad"))["timeout_seconds"] == 20


# ── transport ─────────────────────────────────────────────────────────────────


def test_fetch_json_request_headers_parsing_and_urls(monkeypatch):
    store = submodule("store")
    calls = _patch_urlopen(
        monkeypatch,
        store,
        lambda request, timeout: FakeResponse('[{"word":"blessed","score":1001}]'),
    )
    data = store.fetch_json("https://api.datamuse.com/words?rel_syn=happy&max=5", 9)
    assert data == [{"word": "blessed", "score": 1001}]
    call = calls[0]
    assert call["url"] == "https://api.datamuse.com/words?rel_syn=happy&max=5"
    assert call["method"] == "GET"
    assert call["timeout"] == 9.0
    assert call["headers"]["user-agent"] == store.USER_AGENT
    assert call["headers"]["accept"] == "application/json"

    # Both allowed hosts and paths work.
    store.fetch_json("https://api.dictionaryapi.dev/api/v2/entries/en/happy")
    store.fetch_json("https://api.datamuse.com/sug?s=seren&max=5")
    assert len(calls) == 3

    for bad in (
        "http://api.dictionaryapi.dev/api/v2/entries/en/happy",
        "https://evil.example/api/v2/entries/en/happy",
        "https://api.dictionaryapi.dev/api/v2/entries/fr/happy",
        "https://api.dictionaryapi.dev/api/v2/entries/en",
        "https://api.dictionaryapi.dev/",
        "https://api.datamuse.com/words/extra",
        "https://api.datamuse.com/",
        "https://api.datamuse.com/nope",
        "https://user:pass@api.datamuse.com/words",
        "https://api.datamuse.com:444/words",
        "https://api.datamuse.com/words#frag",
        "not a url",
        "",
    ):
        with pytest.raises(store.WordError) as info:
            store.fetch_json(bad)
        assert info.value.reason == "invalid_url", bad
    assert len(calls) == 3


def test_fetch_json_http_errors(monkeypatch):
    store = submodule("store")
    dict_url = "https://api.dictionaryapi.dev/api/v2/entries/en/zzzznotawordxyz"
    data_url = "https://api.datamuse.com/words?rel_syn=happy&max=5"

    # Dictionary 404: title and message are combined.
    body = json.dumps(
        {
            "title": "No Definitions Found",
            "message": "Sorry pal, we couldn't find definitions for the word.",
            "resolution": "Try later.",
        }
    ).encode()
    _patch_urlopen(monkeypatch, store, lambda request, timeout: _http_error(dict_url, 404, body))
    with pytest.raises(store.WordError) as info:
        store.fetch_json(dict_url)
    err = info.value
    assert err.reason == "not_found" and err.status == 404
    assert "Free Dictionary API" in str(err)
    assert "No Definitions Found" in str(err) and "Sorry pal" in str(err)

    # Datamuse 404 uses the Datamuse service label.
    _patch_urlopen(monkeypatch, store, lambda request, timeout: _http_error(data_url, 404, b"{}"))
    with pytest.raises(store.WordError) as info:
        store.fetch_json(data_url)
    assert info.value.reason == "not_found" and "Datamuse" in str(info.value)

    # 429 with Retry-After.
    _patch_urlopen(
        monkeypatch,
        store,
        lambda request, timeout: _http_error(
            data_url, 429, b'{"code":429,"message":"slow down"}', {"Retry-After": "30"}
        ),
    )
    with pytest.raises(store.WordError) as info:
        store.fetch_json(data_url)
    err = info.value
    assert err.reason == "rate_limited" and err.status == 429 and err.retry_after == 30
    assert "30s" in str(err) and "Datamuse" in str(err) and "slow down" in str(err)

    cases = [
        (400, b'{"code":400,"message":"query param max is not a number."}', "invalid_request", "not a number"),
        (500, b'{"code":500,"message":"There was an error processing your request."}', "http_error", "There was an error"),
        (418, b"teapot", "http_error", "teapot"),
    ]
    for status, raw, reason, needle in cases:
        _patch_urlopen(
            monkeypatch,
            store,
            lambda request, timeout, s=status, raw=raw: _http_error(dict_url, s, raw),
        )
        with pytest.raises(store.WordError) as info:
            store.fetch_json(dict_url)
        assert info.value.reason == reason and info.value.status == status
        assert needle in str(info.value)


def test_fetch_json_network_size_and_json_errors(monkeypatch):
    store = submodule("store")
    url = "https://api.datamuse.com/words?rel_syn=happy&max=3"

    _patch_urlopen(monkeypatch, store, lambda request, timeout: urllib.error.URLError("dns failure"))
    with pytest.raises(store.WordError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error" and "dns failure" in str(info.value)

    _patch_urlopen(monkeypatch, store, lambda request, timeout: TimeoutError("timed out"))
    with pytest.raises(store.WordError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    _patch_urlopen(monkeypatch, store, lambda request, timeout: FakeResponse(b"{not json"))
    with pytest.raises(store.WordError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response" and "Datamuse" in str(info.value)

    _patch_urlopen(monkeypatch, store, lambda request, timeout: FakeResponse(b"\xff\xfe"))
    with pytest.raises(store.WordError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    _patch_urlopen(monkeypatch, store, lambda request, timeout: FakeResponse(b"0123456789"))
    with pytest.raises(store.WordError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"


def test_error_message_and_retry_after():
    store = submodule("store")
    assert store._error_message(b"") == ""
    assert store._error_message(b"plain failure") == "plain failure"
    assert (
        store._error_message(b'{"title":"No Definitions Found","message":"Sorry pal"}')
        == "No Definitions Found: Sorry pal"
    )
    assert store._error_message(b'{"message":"duplicate"}') == "duplicate"
    assert store._error_message(b'{"error":"bad request"}') == "bad request"
    assert store._error_message(b'{"detail":"nested"}') == "nested"
    assert store._retry_after(None) is None
    assert store._retry_after("30") == 30
    assert store._retry_after("soon") is None


# ── define ────────────────────────────────────────────────────────────────────


def test_define_normalizes_entry(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api.dictionaryapi.dev", lambda url: DICT_SERENDIPITY)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.define(_services(tmp_path), "Serendipity")
    assert result["ok"] is True and result["service"] == "define"
    assert result["word"] == "serendipity"
    assert result["phonetic"] == "/ˌsɛɹ.ənˈdɪp.ɪ.ti/"
    assert (
        result["audio"]
        == "https://api.dictionaryapi.dev/media/pronunciations/en/En-uk-serendipity.ogg.mp3"
    )
    assert result["meanings"] == [
        {
            "part_of_speech": "noun",
            "definitions": [
                {
                    "definition": "An unsought, unintended, and/or unexpected discovery.",
                    "example": "Finding that book was pure serendipity.",
                    "synonyms": ["fortuity"],
                },
                {
                    "definition": "The occurrence of events by chance in a happy way.",
                },
            ],
        }
    ]
    assert result["source_urls"] == ["https://en.wiktionary.org/wiki/serendipity"]
    assert "dictionaryapi.dev" in result["attribution"]
    assert "not authoritative" in result["disclaimer"].lower()
    assert fake.calls[0]["url"] == "https://api.dictionaryapi.dev/api/v2/entries/en/serendipity"
    assert fake.calls[0]["timeout"] == 20

    # Limit caps definitions per part of speech; entries merge; source URLs dedupe.
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("entries/en/happy", lambda url: DICT_MULTI)]))
    happy = store.define(_services(tmp_path), "happy", limit=3)
    assert happy["word"] == "happy"
    assert happy["phonetic"] == "/ˈhæpi/"
    assert happy["audio"] == "https://audio.invalid/happy.mp3"
    assert [m["part_of_speech"] for m in happy["meanings"]] == ["adjective", "noun", "verb"]
    adjective = happy["meanings"][0]["definitions"]
    assert [d["definition"] for d in adjective] == [
        "Feeling pleasure.",
        "Willing.",
        "Fortunate.",
    ]
    assert adjective[0]["synonyms"] == ["glad", "joyful"]
    assert adjective[1]["synonyms"] == ["content"]
    assert happy["meanings"][1]["definitions"] == [{"definition": "A happy person."}]
    assert happy["meanings"][2]["definitions"] == [{"definition": "To make happy."}]
    assert happy["source_urls"] == [
        "https://en.wiktionary.org/wiki/happy#English",
        "https://example.invalid/happy",
    ]

    one = store.define(_services(tmp_path), "happy", limit=1)
    assert [len(m["definitions"]) for m in one["meanings"]] == [1, 1, 1]

    # Apostrophes/hyphens are accepted and URL-encoded; missing optional fields omitted.
    minimal = [
        {
            "word": "can't",
            "meanings": [
                {
                    "partOfSpeech": "verb",
                    "definitions": [
                        {"definition": "Cannot.", "example": "", "synonyms": [], "antonyms": ["can"]}
                    ],
                }
            ],
        }
    ]
    fake2 = FakeFetcher([("entries/en/can", lambda url: minimal)])
    monkeypatch.setattr(store, "fetch_json", fake2)
    apostrophe = store.define(_services(tmp_path), "CAN'T", limit=5)
    assert apostrophe["word"] == "can't"
    assert apostrophe["meanings"] == [
        {"part_of_speech": "verb", "definitions": [{"definition": "Cannot."}]}
    ]
    assert "phonetic" not in apostrophe and "audio" not in apostrophe
    assert "source_urls" not in apostrophe
    assert fake2.calls[0]["url"].endswith("/api/v2/entries/en/can%27t")
    assert _query(fake2.calls[0]["url"]) == {}

    well_known = [
        {
            "word": "well-known",
            "meanings": [
                {"partOfSpeech": "adjective", "definitions": [{"definition": "Famous."}]}
            ],
        }
    ]
    fake3 = FakeFetcher([("entries/en/well-known", lambda url: well_known)])
    monkeypatch.setattr(store, "fetch_json", fake3)
    hyphen = store.define(_services(tmp_path), "well-known")
    assert hyphen["word"] == "well-known"
    assert fake3.calls[0]["url"].endswith("/api/v2/entries/en/well-known")


def test_define_not_found_and_invalid_payloads(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    # HTTP 404 from fetch_json becomes a friendly not_found error.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (
                    "entries/en/zzzznotawordxyz",
                    store.WordError("Free Dictionary API request failed (HTTP 404): No Definitions Found", reason="not_found", status=404),
                )
            ]
        ),
    )
    with pytest.raises(store.WordError) as info:
        store.define(services, "zzzznotawordxyz")
    assert info.value.reason == "not_found" and info.value.status == 404
    assert "No definitions found for 'zzzznotawordxyz'" in str(info.value)

    # Empty 200 list is treated as not_found.
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("entries/en/empty", lambda url: [])]))
    with pytest.raises(store.WordError) as info:
        store.define(services, "empty")
    assert info.value.reason == "not_found"

    bad_payloads = [
        {"error": "nope"},
        "text",
        None,
        [5],
        [{"word": "x", "meanings": "broken"}],
        [{"word": "x", "meanings": [{"partOfSpeech": "noun", "definitions": []}]}],
        [{"word": "x", "meanings": [{"partOfSpeech": "noun", "definitions": [{"definition": " "}]}]}],
    ]
    for payload in bad_payloads:
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("entries/en/bad", lambda url, p=payload: p)]))
        with pytest.raises(store.WordError) as info:
            store.define(services, "bad")
        assert info.value.reason == "invalid_response", payload

    bad_words = [
        "",
        "   ",
        5,
        None,
        "two words",
        "word!",
        "-lead",
        "a" * 65,
        "bad/word",
        "bad\nword",
        "café",
    ]
    for word in bad_words:
        with pytest.raises(store.WordError) as info:
            store.define(services, word)
        assert info.value.reason == "invalid_word", word

    for limit in (0, 11, -1, True, "3", 2.5):
        with pytest.raises(store.WordError) as info:
            store.define(services, "happy", limit=limit)
        assert info.value.reason == "invalid_limit", limit


# ── related ───────────────────────────────────────────────────────────────────


def test_related_kinds_and_normalization(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    cases = [
        ("synonyms", "rel_syn", DATAMUSE_SYN),
        ("antonyms", "rel_ant", [{"word": "sad", "score": 32055}]),
        ("rhymes", "rel_rhy", DATAMUSE_RHYMES),
        ("means_like", "ml", [{"word": "luck", "score": 31365}]),
    ]
    for kind, param, payload in cases:
        fake = FakeFetcher([("api.datamuse.com/words", lambda url, p=payload: p)])
        monkeypatch.setattr(store, "fetch_json", fake)
        term = "orange" if kind == "rhymes" else ("serendipity" if kind == "means_like" else "happy")
        result = store.related(services, term, kind)
        assert result["ok"] is True and result["service"] == "related"
        assert result["word"] == term and result["kind"] == kind
        assert result["count"] == len(payload)
        assert result["results"][0]["word"] == payload[0]["word"]
        query = _query(fake.calls[0]["url"])
        assert query[param] == [term]
        assert query["max"] == ["10"]
        assert fake.calls[0]["url"].startswith("https://api.datamuse.com/words?")
        assert "datamuse.com" in result["attribution"]

    # Default kind is synonyms, custom limit respected, and results trimmed.
    fake = FakeFetcher([("api.datamuse.com/words", lambda url: DATAMUSE_SYN)])
    monkeypatch.setattr(store, "fetch_json", fake)
    defaulted = store.related(services, "happy")
    assert defaulted["kind"] == "synonyms" and defaulted["count"] == 3
    limited = store.related(services, "happy", "synonyms", limit=2)
    assert limited["results"] == DATAMUSE_SYN[:2] and limited["count"] == 2
    assert _query(fake.calls[-1]["url"])["max"] == ["2"]
    maxed = store.related(services, "happy", limit=20)
    assert maxed["count"] == 3  # fake payload only has 3
    assert _query(fake.calls[-1]["url"])["max"] == ["20"]

    # Words with apostrophes are encoded.
    store.related(services, "can't", "synonyms")
    assert _query(fake.calls[-1]["url"])["rel_syn"] == ["can't"]

    # Missing or non-numeric scores are omitted; float scores kept.
    rows = [
        {"word": "let phil", "numSyllables": 2},
        {"word": "orange", "score": 6.0},
        {"word": "bool", "score": True},
        {"word": "text", "score": "5"},
    ]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.datamuse.com/words", lambda url: rows)]))
    sparse = store.related(services, "forgetful", "rhymes")
    assert sparse["results"] == [
        {"word": "let phil"},
        {"word": "orange", "score": 6.0},
        {"word": "bool"},
        {"word": "text"},
    ]

    # Empty list is a successful empty result with a note.
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.datamuse.com/words", lambda url: [])]))
    empty = store.related(services, "zzzznotawordxyz", "synonyms")
    assert empty["ok"] is True and empty["count"] == 0 and empty["results"] == []
    assert "No synonyms results" in empty["note"]


def test_related_validation_and_bad_payloads(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    for kind in ("synonym", "sp", "", 5):
        with pytest.raises(store.WordError) as info:
            store.related(services, "happy", kind)
        assert info.value.reason == "invalid_kind", kind
    # None means the default synonyms kind.
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.datamuse.com/words", lambda url: DATAMUSE_SYN)]))
    assert store.related(services, "happy", None)["kind"] == "synonyms"

    for limit in (0, 21, -1, True, "10", 2.5):
        with pytest.raises(store.WordError) as info:
            store.related(services, "happy", "synonyms", limit=limit)
        assert info.value.reason == "invalid_limit", limit

    for bad_word in ("", "two words", "bad/word", 5):
        with pytest.raises(store.WordError) as info:
            store.related(services, bad_word)
        assert info.value.reason == "invalid_word", bad_word

    for payload in ({"words": []}, "x", None, [5], [{"score": 5}], [{"word": ""}]):
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.datamuse.com/words", lambda url, p=payload: p)]))
        with pytest.raises(store.WordError) as info:
            store.related(services, "happy")
        assert info.value.reason == "invalid_response", payload


# ── suggest ───────────────────────────────────────────────────────────────────


def test_suggest_normalization_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    fake = FakeFetcher([("api.datamuse.com/sug", lambda url: DATAMUSE_SUGGEST)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.suggest(services, "Seren")
    assert result["ok"] is True and result["service"] == "suggest"
    assert result["prefix"] == "seren"
    assert result["count"] == 3
    assert result["results"][0] == {"word": "serenity", "score": 224065}
    query = _query(fake.calls[0]["url"])
    assert query == {"s": ["seren"], "max": ["5"]}
    assert fake.calls[0]["url"].startswith("https://api.datamuse.com/sug?")
    assert "datamuse.com" in result["attribution"]

    limited = store.suggest(services, "seren", limit=2)
    assert limited["results"] == DATAMUSE_SUGGEST[:2]
    assert _query(fake.calls[-1]["url"])["max"] == ["2"]
    maxed = store.suggest(services, "seren", limit=10)
    assert maxed["count"] == 3
    assert _query(fake.calls[-1]["url"])["max"] == ["10"]

    # Missing/non-numeric score omitted.
    rows = [{"word": "let phil", "numSyllables": 2}, {"word": "serene", "score": 10}]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.datamuse.com/sug", lambda url: rows)]))
    sparse = store.suggest(services, "seren")
    assert sparse["results"] == [{"word": "let phil"}, {"word": "serene", "score": 10}]

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.datamuse.com/sug", lambda url: [])]))
    empty = store.suggest(services, "zzzz")
    assert empty["ok"] is True and empty["count"] == 0 and empty["results"] == []
    assert "No suggestions" in empty["note"]

    for prefix in ("", "   ", 5, None, "two words", "word!", "-lead", "a" * 65, "bad/word"):
        with pytest.raises(store.WordError) as info:
            store.suggest(services, prefix)
        assert info.value.reason == "invalid_prefix", prefix

    for limit in (0, 11, -1, True, "5", 2.5):
        with pytest.raises(store.WordError) as info:
            store.suggest(services, "seren", limit=limit)
        assert info.value.reason == "invalid_limit", limit

    for payload in ({"word": "serenity"}, "x", None, [5], [{"score": 1}], [{"word": ""}]):
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([("api.datamuse.com/sug", lambda url, p=payload: p)]))
        with pytest.raises(store.WordError) as info:
            store.suggest(services, "seren")
        assert info.value.reason == "invalid_response", payload


# ── tools through TestHost ────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", _router)

    with _host(tmp_path) as host:
        status = host.call_tool("word_status", {})
        assert status["plugin"] == "word-desk" and status["keyless"] is True

        definition = host.call_tool("word_define", {"word": "Serendipity", "limit": 1})
        assert definition["word"] == "serendipity"
        assert len(definition["meanings"][0]["definitions"]) == 1

        synonyms = host.call_tool("word_related", {"word": "happy"})
        assert synonyms["kind"] == "synonyms" and synonyms["count"] == 3
        assert synonyms["results"][0] == {"word": "blessed", "score": 1001}

        rhymes = host.call_tool("word_related", {"word": "orange", "kind": "rhymes"})
        assert rhymes["results"] == [{"word": "door hinge", "score": 6}]

        suggestions = host.call_tool("word_suggest", {"prefix": "seren", "limit": 2})
        assert suggestions["prefix"] == "seren" and suggestions["count"] == 2

        missing = host.call_tool("word_define", {"word": "zzzznotawordxyz"})
        assert isinstance(missing, ToolError)
        assert missing.details == {"reason": "not_found", "status": 404}

        bad_word = host.call_tool("word_define", {"word": "two words"})
        assert isinstance(bad_word, ToolError) and bad_word.details["reason"] == "invalid_word"

        bad_kind = host.call_tool("word_related", {"word": "happy", "kind": "synonym"})
        assert isinstance(bad_kind, ToolError) and bad_kind.details["reason"] == "invalid_kind"

        bad_limit = host.call_tool("word_related", {"word": "happy", "limit": 21})
        assert isinstance(bad_limit, ToolError) and bad_limit.details["reason"] == "invalid_limit"

        bad_prefix = host.call_tool("word_suggest", {"prefix": "bad/prefix"})
        assert isinstance(bad_prefix, ToolError) and bad_prefix.details["reason"] == "invalid_prefix"

        # Rate limit details flow through as retry_after.
        def limited(url, timeout=20):
            raise store.WordError(
                "Datamuse rate limit reached (HTTP 429; retry after 15s)",
                reason="rate_limited",
                status=429,
                retry_after=15,
            )

        monkeypatch.setattr(store, "fetch_json", limited)
        error = host.call_tool("word_related", {"word": "happy"})
        assert isinstance(error, ToolError)
        assert error.details == {"reason": "rate_limited", "status": 429, "retry_after": 15}
        assert "15s" in error.message

        # Host-side argument validation.
        with pytest.raises(ArgumentError):
            host.call_tool("word_define", {})
        with pytest.raises(ArgumentError):
            host.call_tool("word_define", {"word": 5})
        with pytest.raises(ArgumentError):
            host.call_tool("word_define", {"word": "happy", "limit": "3"})
        with pytest.raises(ArgumentError):
            host.call_tool("word_related", {"word": "happy", "kind": 5})
        with pytest.raises(ArgumentError):
            host.call_tool("word_suggest", {"prefix": "seren", "bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("word_status", {"bogus": True})


def test_tool_handlers_return_toolerror_for_errors(tmp_path, monkeypatch):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            store.WordError("slow down", reason="rate_limited", status=429, retry_after=20)
        ),
    )
    results = [
        tools.handle_define(services, tools.DefineParams(word="happy")),
        tools.handle_related(services, tools.RelatedParams(word="happy")),
        tools.handle_suggest(services, tools.SuggestParams(prefix="seren")),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details == {"reason": "rate_limited", "status": 429, "retry_after": 20}

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_define(services, tools.DefineParams(word="happy")),
        tools.handle_related(services, tools.RelatedParams(word="happy")),
        tools.handle_suggest(services, tools.SuggestParams(prefix="seren")),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    monkeypatch.setattr(tools, "_status", boom)
    status_error = tools.handle_status(services)
    assert isinstance(status_error, ToolError)
    assert status_error.details["reason"] == "internal_error"


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_failures(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", _router)

    with _host(tmp_path) as host:
        root = host.run_command("word")
        assert root.status == 0
        assert "eva word status" in root.text
        assert "not authoritative" in root.text.lower()

        status_text = host.run_command("word status")
        assert status_text.status == 0
        assert "Word Desk 0.1.0" in status_text.text
        assert "2027-02-01" in status_text.text
        assert "Datamuse" in status_text.text

        status_json = host.run_command("word status", ["--json"])
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "word-desk"
        assert payload["sources"]["datamuse"]["key_required_from"] == "2027-02-01"

        define_text = host.run_command("word define", ["serendipity", "--limit", "1"])
        assert define_text.status == 0
        assert "serendipity" in define_text.text
        assert "/ˌsɛɹ.ənˈdɪp.ɪ.ti/" in define_text.text
        assert "noun" in define_text.text
        assert "1. An unsought, unintended, and/or unexpected discovery." in define_text.text
        assert "e.g. Finding that book was pure serendipity." in define_text.text
        assert "Sources: https://en.wiktionary.org/wiki/serendipity" in define_text.text
        assert "Audio: https://api.dictionaryapi.dev/media/" in define_text.text
        assert "not authoritative" in define_text.text.lower()

        define_json = host.run_command("word define", ["serendipity", "--json"])
        definition = json.loads(define_json.text)
        assert definition["word"] == "serendipity"
        assert len(definition["meanings"][0]["definitions"]) == 2

        related_text = host.run_command("word related", ["happy"])
        assert related_text.status == 0
        assert "happy — synonyms (3):" in related_text.text
        assert "  - blessed (score 1001)" in related_text.text
        assert "Datamuse" in related_text.text

        related_json = host.run_command(
            "word related", ["orange", "--kind", "rhymes", "--limit", "1", "--json"]
        )
        rhymes = json.loads(related_json.text)
        assert rhymes["kind"] == "rhymes"
        assert rhymes["results"] == [{"word": "door hinge", "score": 6}]

        suggest_text = host.run_command("word suggest", ["seren", "--limit", "2"])
        assert suggest_text.status == 0
        assert "seren — suggestions (2):" in suggest_text.text
        assert "  - serenity (score 224065)" in suggest_text.text

        suggest_json = host.run_command("word suggest", ["seren", "--json"])
        assert json.loads(suggest_json.text)["count"] == 3

        # Failures exit 1 with a leading ✗.
        bad_define = host.run_command("word define", ["two words"])
        assert bad_define.status == 1 and bad_define.text.startswith("✗")
        bad_kind = host.run_command("word related", ["happy", "--kind", "bogus"])
        assert bad_kind.status == 1 and bad_kind.text.startswith("✗")
        bad_limit = host.run_command("word suggest", ["seren", "--limit", "99"])
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        missing = host.run_command("word define", ["zzzznotawordxyz"])
        assert missing.status == 1 and missing.text.startswith("✗")
        assert "No definitions found" in missing.text

        # Unexpected exceptions stay inside the CLI boundary.
        cli_module = submodule("cli")
        monkeypatch.setattr(
            cli_module,
            "define",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("kaboom")),
        )
        unexpected = host.run_command("word define", ["happy"])
        assert unexpected.status == 1
        assert unexpected.text.startswith("✗ unexpected define error (RuntimeError): kaboom")
