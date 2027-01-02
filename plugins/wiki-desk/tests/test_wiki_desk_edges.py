"""Wiki Desk edge tests: fetch_json, HTTP/network failures, CLI and tool boundaries (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import date

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from wiki_desk_test_support import load_package, submodule

EINSTEIN_SUMMARY = {
    "type": "standard",
    "title": "Albert Einstein",
    "description": "German-born theoretical physicist (1879–1955)",
    "extract": "Albert Einstein was a German-born theoretical physicist.",
    "extract_html": "<p><b>Albert Einstein</b> was a German-born theoretical physicist.</p>",
    "thumbnail": {
        "source": "https://thumb.wikimedia.org/wikipedia/commons/thumb/2/28/Einstein.jpg/330px-Einstein.jpg",
        "width": 330,
        "height": 408,
    },
    "pageid": 736,
    "content_urls": {
        "desktop": {"page": "https://en.wikipedia.org/wiki/Albert_Einstein"}
    },
}

SEARCH_FIXTURE = {
    "pages": [
        {
            "id": 25220,
            "key": "Quantum_computing",
            "title": "Quantum computing",
            "excerpt": 'List of <span class="searchmatch">quantum</span> computing &amp; more',
            "description": "Computer hardware technology",
        }
    ]
}

ONTHISDAY_FIXTURE = {
    "events": [
        {
            "year": 2024,
            "text": "Two aircraft collide on a runway at Haneda Airport in Tokyo.",
            "pages": [
                {
                    "title": "2024_Haneda_Airport_runway_collision",
                    "titles": {"normalized": "2024 Haneda Airport runway collision"},
                }
            ],
        }
    ]
}

RANDOM_FIXTURE = {
    "type": "standard",
    "title": "Yellow-whiskered greenbul",
    "description": "A species of songbird",
    "extract": "The yellow-whiskered greenbul is a bird.",
    "pageid": 12345,
    "content_urls": {
        "desktop": {"page": "https://en.wikipedia.org/wiki/Yellow-whiskered_greenbul"}
    },
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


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


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


# ── fetch_json ────────────────────────────────────────────────────────────────


def test_fetch_json_headers_timeout_and_host_checks(monkeypatch):
    store = submodule("store")
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append({"request": request, "timeout": timeout})
        return _FakeUrlResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    url = "https://en.wikipedia.org/api/rest_v1/page/summary/Albert_Einstein"
    assert store.fetch_json(url, 17) == {"ok": True}
    assert calls[0]["timeout"] == 17
    request = calls[0]["request"]
    assert request.full_url == url
    assert request.get_method() == "GET"
    assert request.get_header("User-agent") == "EvaWikiDesk/0.1 (contact@example.invalid)"
    assert request.get_header("Accept") == "application/json"
    assert calls[0]["timeout"] == 17

    bad_urls = [
        "http://en.wikipedia.org/api/rest_v1/page/summary/Test",
        "ftp://en.wikipedia.org/x",
        "https://evil.example/x",
        "https://en.wikipedia.org.evil.example/x",
        "https://user:pass@en.wikipedia.org/x",
        "https:///x",
        "",
    ]
    for bad in bad_urls:
        with pytest.raises(store.WikiError) as info:
            store.fetch_json(bad)
        assert info.value.reason == "invalid_url", bad
    assert len(calls) == 1

    # api.wikimedia.org is also allowed.
    assert store.fetch_json("https://api.wikimedia.org/feed/v1/x", 5) == {"ok": True}
    assert len(calls) == 2


def test_fetch_json_http_errors(monkeypatch):
    store = submodule("store")
    url = "https://en.wikipedia.org/api/rest_v1/page/summary/Missing"

    def raise_http(code, body=b"", reason="Error"):
        def fake_urlopen(request, timeout=0):
            raise urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(body))

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    raise_http(404, b'{"detail": "The language you have requested is not yet supported."}')
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "not yet supported" in str(info.value)

    raise_http(404, b'{"status": 404, "type": "Internal error"}')
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert "Internal error" in str(info.value)

    raise_http(429, b'{"detail": "Too many requests"}')
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "Too many requests" in str(info.value)

    raise_http(
        503,
        b'{"errorKey": "rest-search-error", "httpCode": 500, "messageTranslations": '
        b'{"en": "Search is currently too busy. Please try again later."}}',
    )
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert info.value.status == 503
    assert "too busy" in str(info.value)

    def raise_url_error(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"
    assert "dns failure" in str(info.value)

    def raise_timeout(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", raise_timeout)
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"


def test_fetch_json_size_cap_and_invalid_json(monkeypatch):
    store = submodule("store")
    url = "https://en.wikipedia.org/api/rest_v1/page/summary/Test"

    def fake_urlopen(request, timeout=0):
        return _FakeUrlResponse(b'{"a": 1, "b": 2}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: _FakeUrlResponse(b"not json"))
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=0: _FakeUrlResponse(b"\xff\xfe\x00")
    )
    with pytest.raises(store.WikiError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


# ── settings and tool boundaries ──────────────────────────────────────────────


def test_timeout_and_default_language_settings_flow(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        [
            (
                "fr.wikipedia.org/api/rest_v1/page/summary/Paris",
                {"type": "standard", "title": "Paris", "extract": "Paris est la capitale."},
            ),
            (
                "fr.wikipedia.org/w/rest.php/v1/search/page",
                {"pages": [{"id": 1, "title": "Paris", "excerpt": "Capitale", "description": "Ville"}]},
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(
        tmp_path, default_language="fr", request_timeout_seconds=35
    )
    result = store.summary(services, "Paris")
    assert result["lang"] == "fr"
    assert result["url"] == "https://fr.wikipedia.org/wiki/Paris"
    assert fake.calls[0]["timeout"] == 35
    found = store.search(services, "Paris")
    assert found["lang"] == "fr"
    assert fake.calls[1]["timeout"] == 35

    error = tools.handle_summary(
        _services(tmp_path, default_language="EN"), tools.SummaryParams(title="Paris")
    )
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_language"

    error = tools.handle_summary(
        _services(tmp_path, default_language="fr"),
        tools.SummaryParams(title="Paris", lang=""),
    )
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_language"


def test_tool_handlers_return_toolerror_for_store_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def fake_404(url, timeout=20):
        raise store.WikiError(
            "Wikipedia request failed (HTTP 404): Not found",
            reason="not_found",
            status=404,
        )

    monkeypatch.setattr(store, "fetch_json", fake_404)
    error = tools.handle_random(services, tools.RandomParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "not_found"
    assert error.details["status"] == 404

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda url, timeout=20: {
            "type": "standard",
            "title": "",
            "extract": "x",
        },
    )
    error = tools.handle_random(services, tools.RandomParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_error_paths(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("page/summary/Albert_Einstein", EINSTEIN_SUMMARY),
            ("w/rest.php/v1/search/page", SEARCH_FIXTURE),
            (
                "api.wikimedia.org/feed/v1/wikipedia/en/onthisday/events/01/02",
                ONTHISDAY_FIXTURE,
            ),
            ("page/random/summary", RANDOM_FIXTURE),
            (
                "page/summary/Missing_Page",
                store.WikiError(
                    "Wikipedia request failed (HTTP 404): Not Found",
                    reason="not_found",
                    status=404,
                ),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="wiki-desk") as host:
        root = host.run_command("wiki", {})
        assert root.status == 0
        assert "Usage: eva wiki status" in root.text

        status_text = host.run_command("wiki status", {})
        assert status_text.status == 0
        assert "Wiki desk: keyless" in status_text.text
        assert "CC BY-SA 4.0" in status_text.text
        status_json = host.run_command("wiki status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["default_language"] == "en"

        summary_text = host.run_command("wiki summary", ["Albert Einstein"])
        assert summary_text.status == 0
        assert "Albert Einstein" in summary_text.text
        assert "License: CC BY-SA 4.0" in summary_text.text
        summary_json = host.run_command(
            "wiki summary", {"title": "Albert Einstein", "html": True, "json": True}
        )
        assert summary_json.status == 0
        summary_payload = json.loads(summary_json.text)
        assert summary_payload["title"] == "Albert Einstein"
        assert summary_payload["extract_html"] == EINSTEIN_SUMMARY["extract_html"]

        search_text = host.run_command("wiki search", ["quantum computing", "--limit", "2"])
        assert search_text.status == 0
        assert "1 result(s)" in search_text.text
        assert "Quantum computing" in search_text.text
        search_json = host.run_command(
            "wiki search", {"query": "quantum computing", "limit": 2, "json": True}
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["count"] == 1

        today_text = host.run_command("wiki today", {"month": 1, "day": 2})
        assert today_text.status == 0
        assert "01-02" in today_text.text
        assert "2024" in today_text.text
        assert "Haneda" in today_text.text
        today_json = host.run_command("wiki today", {"month": 1, "day": 2, "json": True})
        assert today_json.status == 0
        assert json.loads(today_json.text)["count"] == 1

        random_text = host.run_command("wiki random", {})
        assert random_text.status == 0
        assert "Random article" in random_text.text
        assert "Yellow-whiskered greenbul" in random_text.text
        random_json = host.run_command("wiki random", {"json": True})
        assert random_json.status == 0
        assert json.loads(random_json.text)["service"] == "random"

        missing = host.run_command(
            "wiki summary", {"title": "Missing Page", "no_resolve": True}
        )
        assert missing.status == 1
        assert missing.text.startswith("✗")

        bad_limit = host.run_command("wiki search", {"query": "x", "limit": 99})
        assert bad_limit.status == 1
        assert bad_limit.text.startswith("✗")

        bad_lang = host.run_command(
            "wiki summary", {"title": "Albert Einstein", "lang": "EN"}
        )
        assert bad_lang.status == 1
        assert bad_lang.text.startswith("✗")

        bad_date = host.run_command("wiki today", {"month": 13, "day": 2})
        assert bad_date.status == 1
        assert bad_date.text.startswith("✗")


def test_cli_catches_unexpected_exceptions(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    cli = submodule("cli")
    services = FakeServices(profile_home=tmp_path, settings={})

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    with TestHost(module.plugin, services=services, plugin_id="wiki-desk") as host:
        result = host.run_command("wiki random", {})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text

    monkeypatch.setattr(
        cli,
        "status",
        lambda services: (_ for _ in ()).throw(RuntimeError("status boom")),
    )
    services2 = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services2, plugin_id="wiki-desk") as host:
        result = host.run_command("wiki status", {})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text
