"""Court Desk edges: transport, redaction, validation and normalization helpers."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from court_desk_test_support import load_package, submodule


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code: int, body: bytes, *, retry_after: str | None = None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        "https://www.courtlistener.com/api/rest/v4/search/",
        code,
        "error",
        headers,
        io.BytesIO(body),
    )


def _raiser(exc):
    def fake_urlopen(request, timeout=None):
        raise exc

    return fake_urlopen


def _services(tmp_path, *, settings=None):
    return FakeServices(profile_home=tmp_path, settings=settings or {}).to_services()


def test_fetch_json_refuses_non_https(monkeypatch):
    store = submodule("store")
    called = []
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda *a, **k: called.append((a, k)),
    )
    for url in (
        "http://www.courtlistener.com/api/rest/v4/courts/",
        "ftp://www.courtlistener.com/x",
        "https://user:pass@www.courtlistener.com/api/rest/v4/courts/",
        "not-a-url",
    ):
        with pytest.raises(store.CourtDeskError) as info:
            store.fetch_json("GET", url)
        assert info.value.reason == "invalid_url"
    assert called == []


def test_fetch_json_sends_headers_and_returns_json(monkeypatch):
    store = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeUrlResponse(json.dumps({"count": 1, "results": []}).encode())

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    data = store.fetch_json(
        "get",
        "https://www.courtlistener.com/api/rest/v4/courts/?id=scotus",
        timeout=7.5,
        headers={"Authorization": "Token tok"},
        secret="tok",
    )
    assert data == {"count": 1, "results": []}
    request = captured["request"]
    assert isinstance(request, urllib.request.Request)
    assert request.full_url == "https://www.courtlistener.com/api/rest/v4/courts/?id=scotus"
    assert request.get_method() == "GET"
    headers = {key.lower(): value for key, value in request.header_items()}
    assert headers["user-agent"] == store.USER_AGENT
    assert headers["accept"] == "application/json"
    assert headers["authorization"] == "Token tok"
    assert captured["timeout"] == 7.5


@pytest.mark.parametrize(
    ("code", "body", "reason", "status"),
    [
        (
            401,
            {"detail": "Authentication credentials were not provided."},
            "auth_required",
            401,
        ),
        (403, {"detail": "Forbidden"}, "auth_required", 403),
        (404, {"detail": "Not found."}, "not_found", 404),
        (429, {"detail": "Request was throttled."}, "rate_limited", 429),
        (500, {"detail": "Server exploded"}, "http_error", 500),
    ],
)
def test_fetch_json_http_error_mapping(monkeypatch, code, body, reason, status):
    store = submodule("store")
    payload = json.dumps(body).encode()
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(code, payload)),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/search/")
    assert info.value.reason == reason
    assert info.value.status == status
    assert info.value.payload == body
    assert f"HTTP {code}" in str(info.value)
    assert body["detail"] in str(info.value)


def test_fetch_json_429_reads_retry_after(monkeypatch):
    store = submodule("store")
    body = json.dumps(
        {"detail": "Request was throttled. Rate limit exceeded: 5/min."}
    ).encode()
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(429, body, retry_after="17")),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 17
    assert "(retry after 17s)" in str(info.value)

    # A non-numeric Retry-After is ignored rather than failing.
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(429, body, retry_after="soon")),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.retry_after is None


def test_fetch_json_400_detail_and_html_error(monkeypatch):
    store = submodule("store")
    body = json.dumps(
        {
            "detail": "Unknown filter parameters are not allowed.",
            "unknown_params": ["full_name__icontains"],
        }
    ).encode()
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(400, body)),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "http_error"
    assert info.value.status == 400
    assert "Unknown filter parameters are not allowed." in str(info.value)

    html = b"<html><head><title>502 Bad Gateway</title></head><body>oops</body></html>"
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(502, html)),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "http_error"
    assert "502 Bad Gateway" in str(info.value)
    assert info.value.payload is None


def test_fetch_json_redacts_secret_from_error_messages(monkeypatch):
    store = submodule("store")
    secret = "tok/secret+1"
    encoded = "tok%2Fsecret%2B1"
    body = json.dumps(
        {"detail": f"Invalid token {secret} (encoded {encoded})"}
    ).encode()
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(401, body)),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json(
            "GET",
            "https://www.courtlistener.com/api/rest/v4/search/",
            headers={"Authorization": f"Token {secret}"},
            secret=secret,
        )
    message = str(info.value)
    assert secret not in message
    assert encoded not in message
    assert "[redacted]" in message
    assert info.value.reason == "auth_required"


def test_fetch_json_invalid_json_too_large_and_utf8(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeUrlResponse(b"not json"),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeUrlResponse(b"\xff\xfe\x00"),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeUrlResponse(b"x" * 20),
    )
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "response_too_large"


def test_fetch_json_network_errors(monkeypatch):
    store = submodule("store")

    def raise_urlerror(request, timeout=None):
        raise urllib.error.URLError(OSError("dns boom with tok-secret"))

    monkeypatch.setattr(store.urllib.request, "urlopen", raise_urlerror)
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json(
            "GET",
            "https://www.courtlistener.com/api/rest/v4/courts/",
            secret="tok-secret",
        )
    assert info.value.reason == "network_error"
    assert "tok-secret" not in str(info.value)
    assert "[redacted]" in str(info.value)

    def raise_timeout(request, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(store.urllib.request, "urlopen", raise_timeout)
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "network_error"
    assert "timed out" in str(info.value)

    def raise_value(request, timeout=None):
        raise ValueError("malformed")

    monkeypatch.setattr(store.urllib.request, "urlopen", raise_value)
    with pytest.raises(store.CourtDeskError) as info:
        store.fetch_json("GET", "https://www.courtlistener.com/api/rest/v4/courts/")
    assert info.value.reason == "network_error"


def test_normalization_helpers():
    store = submodule("store")

    assert store._citations(
        [
            {"volume": 410, "reporter": "U.S.", "page": 113, "type": 1},
            "410 U.S. 113",
            {"cite": "5 F. 55"},
            None,
            "",
        ]
    ) == ["410 U.S. 113", "5 F. 55"]
    assert store._citations("101 Haw. 235") == ["101 Haw. 235"]
    assert store._citations(None) == []
    assert store._citations({"volume": "", "reporter": "U.S.", "page": ""}) == []
    assert store._citations([{"volume": "410", "reporter": "U.S.", "page": "113"}]) == [
        "410 U.S. 113"
    ]

    assert store._date_text("2003-01-10T00:00:00Z") == "2003-01-10"
    assert store._date_text("") is None
    assert store._date_text(None) is None

    assert store._strip_html("<p>Hello <b>world</b><br>next</p>") == "Hello world next"
    assert store._strip_html("a &amp; b &lt; c") == "a & b < c"
    assert store._strip_html(None) == ""
    assert store._strip_html("plain  text\n here") == "plain text here"

    assert store._excerpt("short", 10) == ("short", False)
    assert store._excerpt("x" * 10, 5) == ("xxxx…", True)
    assert store._excerpt("", 10) == (None, False)

    assert store._abs_url("/opinion/1/foo/") == (
        "https://www.courtlistener.com/opinion/1/foo/"
    )
    assert store._abs_url("https://example.org/x") == "https://example.org/x"
    assert store._abs_url("javascript:alert(1)") is None
    assert store._abs_url("") is None
    assert store._abs_url("/" + "x" * 800) is None

    assert store._safe_url("http://supremecourt.gov/") == "http://supremecourt.gov/"
    assert store._safe_url("ftp://example.org") is None
    assert store._safe_url(None) is None

    assert store._numeric_id_from_url(
        "https://www.courtlistener.com/api/rest/v4/opinions/6489975/"
    ) == 6489975
    assert store._numeric_id_from_url(
        "https://www.courtlistener.com/api/rest/v4/dockets/4214664"
    ) == 4214664
    assert store._numeric_id_from_url("https://example.org/opinions/abc/") is None
    assert store._numeric_id_from_url(None) is None
    assert store._court_slug_from_url(
        "https://www.courtlistener.com/api/rest/v4/courts/hawapp/"
    ) == "hawapp"
    assert store._court_slug_from_url("https://example.org/courts/bad!") is None

    assert store._int(True) is None
    assert store._int("12") == 12
    assert store._int("nope") is None
    assert store._text("  a   b ") == "a b"
    assert store._text("   ") is None


def test_snippet_helpers():
    store = submodule("store")
    assert store._snippet_from_opinions("nope") is None
    assert store._snippet_from_opinions(
        [None, {"snippet": ""}, {"snippet": "<mark>hit</mark> &amp; run"}]
    ) == "hit & run"
    assert store._snippet_from_documents(
        [{"snippet": "", "short_description": "", "description": "Desc <b>here</b>"}]
    ) == "Desc here"
    assert store._snippet_from_documents([{"snippet": "<mark>x</mark>"}]) == "x"
    assert store._snippet_from_documents(None) is None


def test_tool_handlers_convert_unexpected_errors(tmp_path, monkeypatch):
    module = load_package()
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(tools, "_status", boom)
    result = tools.handle_status(services)
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"
    assert "RuntimeError" in str(result)

    monkeypatch.setattr(tools, "_search", boom)
    result = tools.handle_search(
        services, tools.SearchParams(query="x")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"

    monkeypatch.setattr(tools, "_detail", boom)
    result = tools.handle_detail(services, tools.DetailParams(id=1))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"

    monkeypatch.setattr(tools, "_courts", boom)
    result = tools.handle_courts(services, tools.CourtsParams())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"


def test_tool_error_details_carry_status_and_retry_after():
    tools = submodule("tools")
    store = submodule("store")
    exc = store.CourtDeskError(
        "CourtListener request failed (HTTP 429): slow down",
        reason="rate_limited",
        status=429,
        retry_after=30,
    )
    error = tools._error(exc)
    assert isinstance(error, ToolError)
    assert error.details == {
        "reason": "rate_limited",
        "status": 429,
        "retry_after": 30,
    }
    plain = tools._error(store.CourtDeskError("bad", reason="invalid_query"))
    assert plain.details == {"reason": "invalid_query"}
