"""GDELT Desk: manifest, DOC 2.0 normalization, query building, CLI and errors (offline)."""
from __future__ import annotations

import io
import json
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from gdelt_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()

GDELT_PAYLOAD = {
    "articles": [
        {
            "url": "https://www.cnnturk.com/story",
            "url_mobile": "",
            "title": "DEPREM SON DAKİKA &amp; <b>Big</b> News",
            "seendate": "20270102T080000Z",
            "socialimage": "https://img.example.com/a.jpg",
            "domain": "cnnturk.com",
            "language": "Turkish",
            "sourcecountry": "Turkey",
        },
        {
            "url": "javascript:alert(1)",
            "title": "bad url",
            "seendate": "20270102T080000Z",
            "domain": "evil.example",
        },
        {
            "url": "https://www.setn.com/news/1965701",
            "url_mobile": "https://www.setn.com/ampnews/1965701",
            "title": "  <b>Taiwan</b>   quake  ",
            "seendate": "20270102T130000Z",
            "socialimage": "",
            "domain": "WWW.SETN.COM",
            "language": "Chinese",
            "sourcecountry": "Taiwan",
        },
        {
            "url": "https://www.setn.com/news/1965701",
            "title": "Duplicate URL",
            "seendate": "20270102T130000Z",
            "domain": "setn.com",
        },
        {
            "url": "http://example.org/a?b=1&c=2",
            "title": "",
            "seendate": "not-a-date",
            "socialimage": "data:image/png;base64,AAAA",
            "domain": "",
            "language": "English",
            "sourcecountry": "",
        },
        "junk",
    ]
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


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


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["gdelt_search", "gdelt_status"]
    assert all(tool.toolset == "gdelt-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: gdelt-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "api.gdeltproject.org/api/v2/doc/doc" in text
    assert "404" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["gdelt", "gdelt search", "gdelt status"]


def test_status_no_network(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=9)

    def fetch(url, headers):
        raise AssertionError("status must not fetch")

    store = store_mod.GdeltStore(services, fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "gdelt-desk"
    assert status["version"] == "0.1.1"
    assert status["checked_at"] == "2027-01-02T16:00:00Z"
    assert status["source"] == "GDELT DOC 2.0 API"
    assert status["verified"] is True
    assert status["verified_at"] == "2027-01-02"
    assert status["endpoint"] == "https://api.gdeltproject.org/api/v2/doc/doc"
    assert status["timeout_seconds"] == 9.0
    assert status["settings"] == {
        "request_timeout_seconds": 9.0,
        "min_interval_seconds": 5.0,
        "rate_limit_cooldown_seconds": 60.0,
    }
    assert status["rate_limit_state"] == {
        "min_interval_seconds": 5.0,
        "cooldown_seconds": 60.0,
        "strikes": 0,
        "cooldown_remaining_seconds": 0,
    }
    assert status["settings_errors"] == []
    assert status["timespans"] == ["15min", "1h", "24h", "7d"]
    assert status["default_timespan"] == "24h"
    assert status["sorts"] == ["hybridrel", "datedesc"]
    assert status["default_sort"] == "hybridrel"
    assert status["maxrecords"] == {"default": 20, "max": 50}
    syntax = status["query_syntax"]
    for key in ("phrase", "or_block", "country", "theme", "language", "domain"):
        assert key in syntax
    assert "sourcecountry:CAN" in syntax["country"]
    assert "theme:" in syntax["theme"]
    assert "sourcelang:" in syntax["language"]
    assert "domain:" in syntax["domain"]
    assert status["geo_api"]["available"] is False
    assert "404" in status["geo_api"]["note"]
    assert "5 seconds" in status["rate_limit"]
    caveats = " ".join(status["caveats"]).lower()
    assert "not a fact-checker" in caveats
    assert "paywalls" in caveats
    assert "duplicates" in caveats
    assert "429" in caveats or "rate_limited" in caveats


def test_search_defaults_and_article_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.gdeltproject.org/api/v2/doc/doc": GDELT_PAYLOAD})
    store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.search("earthquake")
    assert result["ok"] is True
    assert result["fetched_at"] == "2027-01-02T16:00:00Z"
    assert result["source"] == "GDELT DOC 2.0 API"
    assert result["query"] == "earthquake"
    assert result["effective_query"] == "earthquake"
    assert result["country"] is None
    assert result["timespan"] == "24h"
    assert result["maxrecords"] == 20
    assert result["sort"] == "hybridrel"
    assert result["retrieved"] == 6
    assert result["skipped"] == 2
    assert result["duplicates"] == 1
    assert result["count"] == 3
    assert result["empty_body"] is False
    assert "not fact-checked" in result["note"]
    assert any("not a fact-checker" in c for c in result["caveats"])

    articles = result["articles"]
    first = articles[0]
    assert set(first) == {
        "title", "url", "domain", "seendate", "language", "sourcecountry", "socialimage"
    }
    assert first["title"] == "DEPREM SON DAKİKA & Big News"
    assert first["url"] == "https://www.cnnturk.com/story"
    assert first["domain"] == "cnnturk.com"
    assert first["seendate"] == "2027-01-02T08:00:00Z"
    assert first["language"] == "Turkish"
    assert first["sourcecountry"] == "Turkey"
    assert first["socialimage"] == "https://img.example.com/a.jpg"

    second = articles[1]
    assert second["title"] == "Taiwan quake"
    assert second["url"] == "https://www.setn.com/news/1965701"
    assert second["domain"] == "www.setn.com"
    assert second["seendate"] == "2027-01-02T13:00:00Z"
    assert second["language"] == "Chinese"
    assert "socialimage" not in second

    third = articles[2]
    assert third["title"] == "(untitled)"
    assert third["url"] == "http://example.org/a?b=1&c=2"
    assert third["domain"] == "example.org"
    assert third["seendate"] == "not-a-date"
    assert third["language"] == "English"
    assert third["sourcecountry"] is None
    assert "socialimage" not in third

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.gdeltproject.org"
    assert parsed.path == "/api/v2/doc/doc"
    assert _q(url) == {
        "query": ["earthquake"],
        "mode": ["artlist"],
        "format": ["json"],
        "maxrecords": ["20"],
        "timespan": ["24h"],
        "sort": ["hybridrel"],
    }
    assert headers["User-Agent"].startswith("EvaGdeltDesk/0.1")
    assert headers["Accept"] == "application/json"
    assert result["source_url"] == url


def test_country_query_encoding_and_options(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.gdeltproject.org/api/v2/doc/doc": {"articles": []}})
    store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.search(
        '(earthquake OR flood) "climate change" & more',
        timespan="7d",
        maxrecords=10,
        sort="datedesc",
        country="can",
    )
    assert result["query"] == '(earthquake OR flood) "climate change" & more'
    assert result["effective_query"] == (
        '(earthquake OR flood) "climate change" & more sourcecountry:CAN'
    )
    assert result["country"] == "CAN"
    assert result["timespan"] == "7d"
    assert result["maxrecords"] == 10
    assert result["sort"] == "datedesc"
    query = _q(calls[0][0])
    assert query == {
        "query": ['(earthquake OR flood) "climate change" & more sourcecountry:CAN'],
        "mode": ["artlist"],
        "format": ["json"],
        "maxrecords": ["10"],
        "timespan": ["7d"],
        "sort": ["datedesc"],
    }
    raw_url = calls[0][0]
    assert "sourcecountry%3ACAN" in raw_url
    assert '"climate change"' not in raw_url  # quotes are urlencoded
    assert "%22climate+change%22" in raw_url

    # Case-insensitive option values and blank country are normalized.
    store.search("x", timespan="24H", sort="DateDesc", country="  ")
    query = _q(calls[-1][0])
    assert query["timespan"] == ["24h"]
    assert query["sort"] == ["datedesc"]
    assert query["query"] == ["x"]

    store.search("x", country=" CAN ")
    assert _q(calls[-1][0])["query"] == ["x sourcecountry:CAN"]

    for bad_country in ("CA", "CANADA", "C1N", "C", "CAN!"):
        with pytest.raises(store_mod.GdeltError) as info:
            store.search("x", country=bad_country)
        assert info.value.reason == "invalid_country"
    for bad_timespan in ("2h", "15m", "30min", "8d", "1w"):
        with pytest.raises(store_mod.GdeltError) as info:
            store.search("x", timespan=bad_timespan)
        assert info.value.reason == "invalid_timespan"
    for bad_sort in ("dateasc", "toneasc", "newest"):
        with pytest.raises(store_mod.GdeltError) as info:
            store.search("x", sort=bad_sort)
        assert info.value.reason == "invalid_sort"


def test_maxrecords_cap_and_query_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.gdeltproject.org": {"articles": []}})
    store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    assert store.search("x", maxrecords=999)["maxrecords"] == 50
    assert _q(calls[-1][0])["maxrecords"] == ["50"]
    assert store.search("x", maxrecords=0)["maxrecords"] == 1
    assert store.search("x", maxrecords=None)["maxrecords"] == 20
    for bad in ("abc", True, []):
        with pytest.raises(store_mod.GdeltError) as info:
            store.search("x", maxrecords=bad)
        assert info.value.reason == "invalid_maxrecords"

    for bad_query in (None, "", "   ", "line\nbreak", "tab\there"):
        with pytest.raises(store_mod.GdeltError) as info:
            store.search(bad_query)
        assert info.value.reason == "invalid_query"
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("x" * 1001)
    assert info.value.reason == "invalid_query"
    assert store.search("x" * 1000)["query"] == "x" * 1000


def test_empty_and_malformed_upstream_payloads(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")

    fetch, _ = _fetcher({"api.gdeltproject.org": b""})
    store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.search("nothing")
    assert result["count"] == 0
    assert result["empty_body"] is True
    assert "empty response body" in result["note"]

    fetch, _ = _fetcher({"api.gdeltproject.org": {"articles": []}})
    store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.search("nothing")
    assert result["count"] == 0
    assert result["empty_body"] is False
    assert "No matching articles" in result["note"]

    for payload, reason in (
        ({"wrong": []}, "bad_upstream_response"),
        ([], "bad_upstream_response"),
        ("not a dict", "bad_upstream_response"),
        ({"error": "bad query syntax"}, "upstream_error"),
        ({"message": "something broke"}, "upstream_error"),
    ):
        fetch, _ = _fetcher({"api.gdeltproject.org": payload})
        store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch)
        with pytest.raises(store_mod.GdeltError) as info:
            store.search("x")
        assert info.value.reason == reason

    fetch, _ = _fetcher({"api.gdeltproject.org": RuntimeError("boom")})
    store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("x")
    assert info.value.reason == "network"

    fetch, _ = _fetcher({"api.gdeltproject.org": b"<html>oops</html>"})
    store = store_mod.GdeltStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("x")
    assert info.value.reason == "bad_upstream_response"

    # Handler boundary: blank query becomes a ToolError rather than an exception.
    services = _services(tmp_path)
    blank = tools_mod.search(services, tools_mod.SearchParams(query="   "))
    assert isinstance(blank, ToolError)
    assert blank.details["reason"] == "invalid_query"


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def limited(self, *args, **kwargs):
        raise store_mod.GdeltError(
            "GDELT DOC API: rate limited (HTTP 429) — wait at least 5 seconds.",
            reason="rate_limited",
            retry_after=60,
        )

    monkeypatch.setattr(store_mod.GdeltStore, "search", limited)
    result = tools_mod.search(services, tools_mod.SearchParams(query="earthquake"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"
    assert result.details["retry_after_seconds"] == 60
    assert "5 seconds" in str(result.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.GdeltStore, "search", kaboom)
    generic = tools_mod.search(services, tools_mod.SearchParams(query="earthquake"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    for method_name, handler in (("status", tools_mod.status),):
        monkeypatch.setattr(store_mod.GdeltStore, method_name, kaboom)
        generic = handler(services)
        assert isinstance(generic, ToolError)
        assert generic.details["reason"] == "error"
        assert "RuntimeError" in str(generic.message)

    from pydantic import ValidationError

    defaults = tools_mod.SearchParams(query="earthquake")
    assert defaults.timespan == "24h"
    assert defaults.maxrecords == 20
    assert defaults.sort == "hybridrel"
    assert defaults.country is None
    with pytest.raises(ValidationError):
        tools_mod.SearchParams()
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="")
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x" * 1001)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", timespan="2h")
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", maxrecords=51)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", maxrecords=0)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", sort="dateasc")
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", country="C" * 11)


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    state = {"payload": GDELT_PAYLOAD}
    captured = {}
    clock = {"now": NOW}
    slept = []

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        payload = state["payload"]
        if isinstance(payload, Exception):
            raise payload
        return _FakeResponse(payload)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.GdeltStore(services, clock=lambda: clock["now"], sleeper=slept.append)
    result = store.search("earthquake", country="CAN", maxrecords=5)
    assert result["count"] == 3
    assert captured["url"].startswith("https://api.gdeltproject.org/api/v2/doc/doc?")
    query = _q(captured["url"])
    assert query["query"] == ["earthquake sourcecountry:CAN"]
    assert query["maxrecords"] == ["5"]
    assert query["mode"] == ["artlist"] and query["format"] == ["json"]
    assert captured["headers"]["user-agent"].startswith("EvaGdeltDesk/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"
    assert slept == []

    clock["now"] += 30  # leave the 5 s pacing window

    def rate_limited(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            {},
            io.BytesIO(b"Please limit requests to one every 5 seconds."),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("earthquake")
    assert info.value.reason == "rate_limited"
    assert "5 seconds" in str(info.value)
    assert info.value.retry_after == 60

    # The 429 starts a cooldown: the next call fails fast without a network request.
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("earthquake")
    assert info.value.reason == "rate_limited"
    assert "cooling down" in str(info.value).lower()
    assert info.value.retry_after == 60
    assert captured["url"].startswith("https://api.gdeltproject.org/api/v2/doc/doc?")  # unchanged: no call

    clock["now"] += 61  # cooldown expired

    def http_error(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(
            request.full_url, 400, "Bad Request", {}, io.BytesIO(b"Bad query <b>syntax</b>")
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("earthquake")
    assert info.value.reason == "http"
    assert "HTTP 400" in str(info.value)
    assert "Bad query syntax" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("earthquake")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("earthquake")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"   "),
    )
    empty = store.search("earthquake")
    assert empty["count"] == 0 and empty["empty_body"] is True

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(GDELT_PAYLOAD),
    )
    with pytest.raises(store_mod.GdeltError) as info:
        store.search("earthquake")
    assert info.value.reason == "too_large"


def test_pacing_waits_min_interval_between_requests(tmp_path, monkeypatch):
    store_mod = submodule("store")
    clock = {"now": NOW}
    slept = []
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        return _FakeResponse(GDELT_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path)
    store = store_mod.GdeltStore(services, clock=lambda: clock["now"], sleeper=slept.append)

    store.search("earthquake")
    assert slept == [] and len(calls) == 1

    # A second call right away waits the remaining part of the 5 s window.
    clock["now"] += 2
    store.search("earthquake")
    assert slept == [pytest.approx(3.0)] and len(calls) == 2

    # After the window nothing is slept.
    clock["now"] += 10
    store.search("earthquake")
    assert len(slept) == 1 and len(calls) == 3

    # min_interval_seconds=0 disables the pacing sleep entirely.
    other = store_mod.GdeltStore(
        _services(tmp_path, min_interval_seconds=0, rate_limit_cooldown_seconds=0),
        clock=lambda: clock["now"],
        sleeper=slept.append,
    )
    other.search("earthquake")
    other.search("earthquake")
    assert len(slept) == 1 and len(calls) == 5


def test_rate_limit_cooldown_backs_off_and_resets_on_success(tmp_path, monkeypatch):
    store_mod = submodule("store")
    clock = {"now": NOW}
    slept = []
    calls = {"n": 0}

    def rate_limited(request, timeout=None):
        calls["n"] += 1
        raise store_mod.urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            {},
            io.BytesIO(b"Please limit requests to one every 5 seconds."),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    services = _services(tmp_path)
    store = store_mod.GdeltStore(services, clock=lambda: clock["now"], sleeper=slept.append)

    with pytest.raises(store_mod.GdeltError) as first:
        store.search("earthquake")
    assert first.value.reason == "rate_limited"
    assert first.value.retry_after == 60
    assert "Upstream: Please limit requests" in str(first.value)

    # During the cooldown nothing reaches the network, however the clock advances inside it.
    clock["now"] += 30
    with pytest.raises(store_mod.GdeltError) as second:
        store.search("earthquake")
    assert second.value.reason == "rate_limited"
    assert second.value.retry_after == 30
    assert calls["n"] == 1

    # After expiry a new 429 doubles the cooldown (strike 2 -> 120 s).
    clock["now"] += 31
    with pytest.raises(store_mod.GdeltError) as third:
        store.search("earthquake")
    assert third.value.reason == "rate_limited"
    assert third.value.retry_after == 120
    assert calls["n"] == 2

    status = store.status()
    assert status["version"] == "0.1.1"
    assert status["settings"]["min_interval_seconds"] == 5.0
    assert status["settings"]["rate_limit_cooldown_seconds"] == 60.0
    assert status["rate_limit_state"]["strikes"] == 2
    assert status["rate_limit_state"]["cooldown_remaining_seconds"] == 120

    # A success clears strikes and cooldown.
    clock["now"] += 121
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(GDELT_PAYLOAD),
    )
    ok = store.search("earthquake")
    assert ok["count"] == 3
    assert store.rate_limit_state()["strikes"] == 0
    assert store.rate_limit_state()["cooldown_remaining_seconds"] == 0


def test_title_and_seendate_helpers():
    store_mod = submodule("store")
    long_title = "<p>" + "a" * 400 + "</p>"
    cleaned = store_mod._clean_title(long_title)
    assert len(cleaned) == 300
    assert cleaned.endswith("…")
    assert store_mod._clean_title("  <b>A</b> &amp;   B  ") == "A & B"
    assert store_mod._clean_title("") is None
    assert store_mod._normalize_seendate("20270102T080000Z") == "2027-01-02T08:00:00Z"
    assert store_mod._normalize_seendate("2027-01-02T08:00:00Z") == "2027-01-02T08:00:00Z"
    assert store_mod._normalize_seendate("garbage") == "garbage"
    assert store_mod._valid_http_url("javascript:alert(1)") is None
    assert store_mod._valid_http_url("ftp://example.org/a") is None
    assert store_mod._valid_http_url("https://example.org/a b") is None
    assert store_mod._valid_http_url(" https://example.org/a ") == "https://example.org/a"


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="gdelt-desk", services=services)

    root_cmd = _cli_handler(module, "gdelt")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva gdelt status" in root_result.text
    assert "5 seconds" in root_result.text

    status_cmd = _cli_handler(module, "gdelt status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "GDELT Desk: DOC 2.0 API" in status_result.text
    assert "GEO 2.0: omitted" in status_result.text
    json_status = status_cmd(ctx, {"json": True})
    assert json_status.status == 0
    parsed = json.loads(json_status.text)
    assert parsed["ok"] is True
    assert parsed["geo_api"]["available"] is False

    search_cmd = _cli_handler(module, "gdelt search")
    missing = search_cmd(ctx, {"query": None})
    assert missing.status == 1 and missing.text.startswith("✗") and "--query" in missing.text

    def fake_fetch(self, source, url, *, allow_empty=False):
        if "sourcecountry%3ACAN" in url:
            return {"articles": []}
        return GDELT_PAYLOAD

    monkeypatch.setattr(store_mod.GdeltStore, "_fetch_json", fake_fetch)

    human = search_cmd(
        ctx,
        {
            "query": "earthquake",
            "timespan": "24h",
            "max_records": 5,
            "sort": "hybridrel",
            "country": None,
            "json": False,
        },
    )
    assert human.status == 0
    assert "GDELT search: 'earthquake'" in human.text
    assert "3 article(s)" in human.text
    assert "DEPREM SON DAKİKA & Big News" in human.text
    assert "not fact-checked" in human.text

    as_json = search_cmd(
        ctx,
        {
            "query": "earthquake",
            "timespan": "24h",
            "max_records": 5,
            "sort": "hybridrel",
            "country": None,
            "json": True,
        },
    )
    assert as_json.status == 0
    payload = json.loads(as_json.text)
    assert payload["count"] == 3
    assert payload["maxrecords"] == 5

    empty = search_cmd(
        ctx,
        {
            "query": "earthquake",
            "timespan": "1h",
            "max_records": 5,
            "sort": "datedesc",
            "country": "CAN",
            "json": False,
        },
    )
    assert empty.status == 0
    assert "No matching articles" in empty.text

    invalid = search_cmd(
        ctx,
        {
            "query": "earthquake",
            "timespan": "2h",
            "max_records": 5,
            "sort": "hybridrel",
            "country": None,
            "json": False,
        },
    )
    assert invalid.status == 1 and invalid.text.startswith("✗")
    assert "timespan" in invalid.text

    def boom(self, *args, **kwargs):
        raise store_mod.GdeltError(
            "GDELT DOC API: rate limited (HTTP 429) — wait at least 5 seconds.",
            reason="rate_limited",
        )

    monkeypatch.setattr(store_mod.GdeltStore, "_fetch_json", boom)
    failed = search_cmd(
        ctx,
        {
            "query": "earthquake",
            "timespan": "24h",
            "max_records": 5,
            "sort": "hybridrel",
            "country": None,
            "json": False,
        },
    )
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "rate limited" in failed.text
