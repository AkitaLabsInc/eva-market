"""Entity Desk edge tests: fetch_json, HTTP/network failures, timeout flow (offline)."""

from __future__ import annotations

import io
import urllib.error
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from entity_desk_test_support import submodule

APPLE_LEI = "HWUPKR0MPOU8FGXBT394"
APPLE_DETAIL_PAYLOAD = {
    "data": {
        "type": "lei-records",
        "id": APPLE_LEI,
        "attributes": {
            "lei": APPLE_LEI,
            "entity": {"legalName": {"name": "Apple Inc."}, "status": "ACTIVE"},
            "registration": {"status": "ISSUED"},
        },
    }
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        matches = [(fragment, payload) for fragment, payload in self.routes if fragment in url]
        if not matches:
            raise AssertionError(f"unexpected request: {url}")
        _fragment, payload = max(matches, key=lambda item: len(item[0]))
        if isinstance(payload, BaseException):
            raise payload
        if callable(payload):
            payload = payload(url)
        return payload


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
        return _FakeUrlResponse(b'{"data": {"ok": true}}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    url = f"https://api.gleif.org/api/v1/lei-records/{APPLE_LEI}"
    assert store.fetch_json(url, 17) == {"data": {"ok": True}}
    assert calls[0]["timeout"] == 17
    request = calls[0]["request"]
    assert request.full_url == url
    assert request.get_method() == "GET"
    assert request.get_header("User-agent") == "EvaEntityDesk/0.1 (contact@example.invalid)"
    assert request.get_header("Accept") == "application/vnd.api+json"

    bad_urls = [
        "http://api.gleif.org/api/v1/lei-records",
        "ftp://api.gleif.org/api/v1/lei-records",
        "https://evil.example/api/v1/lei-records",
        "https://api.gleif.org.evil.example/api/v1/lei-records",
        "https://user:pass@api.gleif.org/api/v1/lei-records",
        "https://api.gleif.org/api/v2/lei-records",
        "https://api.gleif.org/",
        "https:///api/v1/lei-records",
        "",
    ]
    for bad in bad_urls:
        with pytest.raises(store.EntityError) as info:
            store.fetch_json(bad)
        assert info.value.reason == "invalid_url", bad
    assert len(calls) == 1

    # A query string on the v1 path is accepted.
    store.fetch_json(
        "https://api.gleif.org/api/v1/lei-records?filter%5Bfulltext%5D=Apple", 5
    )
    assert len(calls) == 2
    assert calls[1]["timeout"] == 5


def test_fetch_json_http_errors(monkeypatch):
    store = submodule("store")
    url = f"https://api.gleif.org/api/v1/lei-records/{APPLE_LEI}"

    def raise_http(code, body=b"", reason="Error"):
        def fake_urlopen(request, timeout=0):
            raise urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(body))

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    raise_http(
        404,
        b'{"errors":[{"status":"404","title":"Not Found","detail":"Resource lei-records with id 00000000000000000000 does not exist."}]}',
    )
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "does not exist" in str(info.value)

    raise_http(
        404,
        b'{"errors":[{"status":"404","title":"Resource not found","detail":"Related resource not found"}]}',
    )
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert "Related resource not found" in str(info.value)

    raise_http(
        400,
        b'{"errors":[{"status":"400","title":"Invalid Query Parameter","detail":"The page.size must be between 1 and 200.","source":{"parameter":"page.size"}}]}',
    )
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert info.value.status == 400
    assert "page.size" in str(info.value)

    raise_http(429, b'{"errors":[{"title":"Too Many Requests","detail":"Rate limit exceeded"}]}')
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "Rate limit exceeded" in str(info.value)

    raise_http(503, b"upstream down")
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert info.value.status == 503
    assert "upstream down" in str(info.value)

    # Empty error body falls back to the HTTP reason phrase.
    raise_http(404, b"", reason="Not Found")
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert "Not Found" in str(info.value)

    def raise_url_error(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"
    assert "dns failure" in str(info.value)

    def raise_timeout(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", raise_timeout)
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"


def test_fetch_json_size_cap_and_invalid_json(monkeypatch):
    store = submodule("store")
    url = f"https://api.gleif.org/api/v1/lei-records/{APPLE_LEI}"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0: _FakeUrlResponse(b'{"a": 1, "b": 2}'),
    )
    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=0: _FakeUrlResponse(b"not json")
    )
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0: _FakeUrlResponse(b"\xff\xfe\x00"),
    )
    with pytest.raises(store.EntityError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


# ── settings and tool boundaries ──────────────────────────────────────────────


def test_timeout_setting_flows_to_requests(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("lei-records?", {"data": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path, request_timeout_seconds=35)
    store.search(services, "Apple")
    assert fake.calls[0]["timeout"] == 35

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([(APPLE_LEI, APPLE_DETAIL_PAYLOAD)])
    )
    store.detail(services, APPLE_LEI)
    assert store._timeout(services) == 35
    assert store._timeout(_services(tmp_path, request_timeout_seconds="oops")) == 20


def test_tool_handlers_map_store_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def fake_503(url, timeout=20):
        raise store.EntityError(
            "GLEIF request failed (HTTP 503): Service Unavailable",
            reason="http_error",
            status=503,
        )

    monkeypatch.setattr(store, "fetch_json", fake_503)
    error = tools.handle_detail(services, tools.DetailParams(lei=APPLE_LEI))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "http_error", "status": 503}

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda url, timeout=20: {
            "data": {
                "type": "lei-records",
                "id": APPLE_LEI,
                "attributes": {"lei": APPLE_LEI, "entity": {}, "registration": {}},
            }
        },
    )
    error = tools.handle_detail(services, tools.DetailParams(lei=APPLE_LEI))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    def fake_network(url, timeout=20):
        raise store.EntityError("GLEIF request failed (network error): down", reason="network_error")

    monkeypatch.setattr(store, "fetch_json", fake_network)
    error = tools.handle_search(services, tools.SearchParams(query="Apple"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "network_error"}
