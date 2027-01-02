"""Lobby Desk edges: transport, redaction, validation and normalization helpers."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from lobby_desk_test_support import load_package, submodule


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
        "https://lda.gov/api/v1/filings/",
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
        "http://lda.gov/api/v1/filings/",
        "ftp://lda.gov/api/v1/filings/",
        "https://user:pass@lda.gov/api/v1/filings/",
        "not-a-url",
    ):
        with pytest.raises(store.LobbyDeskError) as info:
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
        "https://lda.gov/api/v1/filings/?filing_year=2025",
        timeout=9.0,
        headers={"Authorization": "Token tok"},
        secret="tok",
    )
    assert data == {"count": 1, "results": []}
    request = captured["request"]
    assert isinstance(request, urllib.request.Request)
    assert request.full_url == "https://lda.gov/api/v1/filings/?filing_year=2025"
    assert request.get_method() == "GET"
    headers = {key.lower(): value for key, value in request.header_items()}
    assert headers["user-agent"] == store.USER_AGENT
    assert headers["accept"] == "application/json"
    assert headers["authorization"] == "Token tok"
    assert captured["timeout"] == 9.0


@pytest.mark.parametrize(
    ("code", "body", "reason", "status"),
    [
        (
            400,
            {"filing_type": ["Select a valid choice. ZZ is not one of the available choices."]},
            "invalid_request",
            400,
        ),
        (401, {"detail": "Invalid token."}, "auth_required", 401),
        (403, {"detail": "Forbidden"}, "auth_required", 403),
        (404, {"detail": "No Filing matches the given query."}, "not_found", 404),
        (429, {"detail": "Request was throttled."}, "rate_limited", 429),
        (500, {"detail": "Server exploded"}, "http_error", 500),
    ],
)
def test_fetch_json_http_error_mapping(monkeypatch, code, body, reason, status):
    store = submodule("store")
    payload = json.dumps(body).encode()
    monkeypatch.setattr(
        store.urllib.request, "urlopen", _raiser(_http_error(code, payload))
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == reason
    assert info.value.status == status
    assert info.value.payload == body
    assert f"HTTP {code}" in str(info.value)
    if "detail" in body:
        assert body["detail"] in str(info.value)
    else:
        assert "filing_type: Select a valid choice." in str(info.value)


def test_fetch_json_429_reads_retry_after(monkeypatch):
    store = submodule("store")
    body = json.dumps(
        {"detail": "Request was throttled. Expected available in 8 seconds."}
    ).encode()
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(429, body, retry_after="8")),
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 8
    assert "(retry after 8s)" in str(info.value)

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        _raiser(_http_error(429, body, retry_after="later")),
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.retry_after is None


def test_fetch_json_html_error_and_empty_body(monkeypatch):
    store = submodule("store")
    html = b"<html><head><title>503 Service Unavailable</title></head><body>later</body></html>"
    monkeypatch.setattr(
        store.urllib.request, "urlopen", _raiser(_http_error(503, html))
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "http_error"
    assert "503 Service Unavailable" in str(info.value)
    assert info.value.payload is None

    monkeypatch.setattr(
        store.urllib.request, "urlopen", _raiser(_http_error(500, b""))
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "http_error"
    assert "request failed" in str(info.value)


def test_fetch_json_redacts_secret_from_error_messages(monkeypatch):
    store = submodule("store")
    secret = "lda/secret+key"
    encoded = "lda%2Fsecret%2Bkey"
    body = json.dumps(
        {"detail": f"Invalid token {secret} (encoded {encoded})"}
    ).encode()
    monkeypatch.setattr(
        store.urllib.request, "urlopen", _raiser(_http_error(401, body))
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json(
            "GET",
            "https://lda.gov/api/v1/filings/",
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
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeUrlResponse(b"\xff\xfe\x00"),
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeUrlResponse(b"x" * 20),
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "response_too_large"


def test_fetch_json_network_errors(monkeypatch):
    store = submodule("store")

    def raise_urlerror(request, timeout=None):
        raise urllib.error.URLError(OSError("dns boom with lda-secret"))

    monkeypatch.setattr(store.urllib.request, "urlopen", raise_urlerror)
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json(
            "GET",
            "https://lda.gov/api/v1/filings/",
            secret="lda-secret",
        )
    assert info.value.reason == "network_error"
    assert "lda-secret" not in str(info.value)
    assert "[redacted]" in str(info.value)

    def raise_timeout(request, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(store.urllib.request, "urlopen", raise_timeout)
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "network_error"
    assert "timed out" in str(info.value)

    def raise_value(request, timeout=None):
        raise ValueError("malformed")

    monkeypatch.setattr(store.urllib.request, "urlopen", raise_value)
    with pytest.raises(store.LobbyDeskError) as info:
        store.fetch_json("GET", "https://lda.gov/api/v1/filings/")
    assert info.value.reason == "network_error"


def test_number_parsing_preserves_values_without_inventing_precision():
    store = submodule("store")
    assert store._number("100000.00") == 100000
    assert isinstance(store._number("100000.00"), int)
    assert store._number("125000.50") == 125000.5
    assert store._number(5000) == 5000
    assert store._number("0") == 0
    assert store._number("-12.5") == -12.5
    assert store._number("1e3") == 1000
    assert store._number(None) is None
    assert store._number(True) is None
    assert store._number("") is None
    assert store._number("abc") is None
    assert store._number("NaN") is None
    assert store._number("Infinity") is None


def test_person_name_and_activity_normalization():
    store = submodule("store")
    assert store._person_name(
        {"first_name": "JOHN", "middle_name": "Q", "last_name": "ROBERTI", "suffix": "JR"}
    ) == "JOHN Q ROBERTI JR"
    assert store._person_name({"nickname": "Bob", "last_name": "Smith"}) == "Bob Smith"
    assert store._person_name({"first_name": "", "last_name": ""}) is None
    assert store._person_name("JOHN ROBERTI") is None
    assert store._person_name(None) is None

    lobbyists, issues = store._lobbyists_and_issues("nope")
    assert lobbyists == [] and issues == []

    activities = [
        {
            "general_issue_code": "BUD",
            "general_issue_code_display": "Budget/Appropriations",
            "description": "Appropriations",
            "lobbyists": [
                {"lobbyist": {"first_name": "JOHN", "last_name": "ROBERTI"}},
                {"lobbyist": {"first_name": "JOHN", "last_name": "ROBERTI"}},
                "bad",
            ],
        },
        {
            "general_issue_code": "BUD",
            "general_issue_code_display": "Budget/Appropriations",
            "description": "Appropriations",
            "lobbyists": [],
        },
        {
            "general_issue_code": "BUD",
            "general_issue_code_display": "Budget/Appropriations",
            "description": "Different description",
            "lobbyists": [{"lobbyist": {"first_name": "JANE", "last_name": "DOE"}}],
        },
        {"general_issue_code": None, "description": None, "lobbyists": [None]},
        "not-a-dict",
    ]
    lobbyists, issues = store._lobbyists_and_issues(activities)
    assert lobbyists == ["JOHN ROBERTI", "JANE DOE"]
    assert issues == [
        {
            "code": "BUD",
            "name": "Budget/Appropriations",
            "description": "Appropriations",
        },
        {
            "code": "BUD",
            "name": "Budget/Appropriations",
            "description": "Different description",
        },
    ]


def test_posted_key_sorts_iso_strings_with_offsets():
    store = submodule("store")
    earlier = store._posted_key({"dt_posted": "2025-01-01T12:03:08-05:00"})
    later = store._posted_key({"dt_posted": "2026-12-29T16:09:27-05:00"})
    zulu = store._posted_key({"dt_posted": "2025-01-01T17:03:08Z"})
    naive = store._posted_key({"dt_posted": "2025-01-01T12:03:08"})
    assert earlier == zulu
    assert naive == earlier - 5 * 3600
    assert later > earlier
    assert store._posted_key({}) == float("-inf")
    assert store._posted_key({"dt_posted": "nope"}) == float("-inf")


def test_filing_row_and_detail_handle_missing_nested_objects():
    store = submodule("store")
    row = store._filing_row(
        {
            "filing_uuid": "4f33e46d-4018-4899-8926-c03bb9977ae2",
            "filing_type": "Q1",
            "filing_year": "2025",
            "filing_period": "first_quarter",
        }
    )
    assert row["id"] == "4f33e46d-4018-4899-8926-c03bb9977ae2"
    assert row["client_name"] is None
    assert row["client_id"] is None
    assert row["registrant_name"] is None
    assert row["registrant_id"] is None
    assert row["filing_year"] == 2025
    assert row["filing_type_label"] == "1st Quarter - Report"
    assert row["income"] is None
    assert row["expenses"] is None
    assert row["dt_posted"] is None
    assert row["url"] is None

    detail = store._filing_detail(
        {
            "filing_uuid": "4f33e46d-4018-4899-8926-c03bb9977ae2",
            "filing_type": "YY",
            "filing_type_display": "",
            "filing_year": 2024,
            "filing_period": "year_end",
            "income": "1000.00",
            "expenses": "",
            "lobbying_activities": None,
        },
        requested_uuid="4f33e46d-4018-4899-8926-c03bb9977ae2",
    )
    assert detail["id"] == "4f33e46d-4018-4899-8926-c03bb9977ae2"
    assert detail["client"] is None and detail["registrant"] is None
    assert detail["type_label"] == "Year-End Report"
    assert detail["income"] == 1000
    assert detail["expenses"] is None
    assert detail["lobbyists"] == [] and detail["issues"] == []
    assert detail["url"] == (
        "https://lda.gov/filings/public/filing/"
        "4f33e46d-4018-4899-8926-c03bb9977ae2/print/"
    )
    assert any("No-activity filing" in note for note in detail["notes"])
    assert any("self-reported" in note for note in detail["notes"])


def test_validation_helpers_and_messages(tmp_path):
    store = submodule("store")
    assert store._clean_match(None) == "any"
    assert store._clean_match(" Client ") == "client"
    assert store._clean_query("   ") is None
    assert store._clean_filing_type(" q4y ") == "Q4Y"
    assert store._clean_filing_type("") is None
    assert store._clean_year("2025") == 2025
    assert store._clean_uuid("4F33E46D-4018-4899-8926-C03BB9977AE2") == (
        "4f33e46d-4018-4899-8926-c03bb9977ae2"
    )
    with pytest.raises(store.LobbyDeskError) as info:
        store._clean_year(1900)
    assert "2019" in str(info.value)
    assert str(store._current_year()) in str(info.value)
    with pytest.raises(store.LobbyDeskError) as info:
        store._clean_filing_type("Q9")
    assert info.value.reason == "invalid_filing_type"
    assert "filing_status" not in str(info.value).lower()


def test_tool_handlers_convert_unexpected_errors(tmp_path, monkeypatch):
    load_package()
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
    result = tools.handle_search(services, tools.SearchParams())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"

    monkeypatch.setattr(tools, "_detail", boom)
    result = tools.handle_detail(
        services, tools.DetailParams(id="4f33e46d-4018-4899-8926-c03bb9977ae2")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"

    monkeypatch.setattr(tools, "_registrants", boom)
    result = tools.handle_registrants(services, tools.RegistrantsParams())
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "internal_error"


def test_tool_error_details_carry_status_and_retry_after():
    tools = submodule("tools")
    store = submodule("store")
    exc = store.LobbyDeskError(
        "Senate LDA API request failed (HTTP 429): slow down",
        reason="rate_limited",
        status=429,
        retry_after=8,
    )
    error = tools._error(exc)
    assert isinstance(error, ToolError)
    assert error.details == {
        "reason": "rate_limited",
        "status": 429,
        "retry_after": 8,
    }
    plain = tools._error(store.LobbyDeskError("bad", reason="invalid_query"))
    assert plain.details == {"reason": "invalid_query"}
