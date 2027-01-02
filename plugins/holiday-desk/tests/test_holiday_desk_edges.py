"""Holiday Desk edge tests: fetch_json, HTTP/network failures, timeout flow (offline)."""

from __future__ import annotations

import io
import urllib.error
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from holiday_desk_test_support import submodule

CA_COUNTRIES = [{"countryCode": "CA", "name": "Canada"}]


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
        return _FakeUrlResponse(b'[{"countryCode": "CA", "name": "Canada"}]')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    url = "https://date.nager.at/api/v3/AvailableCountries"
    assert store.fetch_json(url, 17) == CA_COUNTRIES
    assert calls[0]["timeout"] == 17
    request = calls[0]["request"]
    assert request.full_url == url
    assert request.get_method() == "GET"
    assert request.get_header("User-agent") == "EvaHolidayDesk/0.1 (contact@example.invalid)"
    assert request.get_header("Accept") == "application/json"

    bad_urls = [
        "http://date.nager.at/api/v3/AvailableCountries",
        "ftp://date.nager.at/api/v3/AvailableCountries",
        "https://evil.example/api/v3/AvailableCountries",
        "https://date.nager.at.evil.example/api/v3/AvailableCountries",
        "https://user:pass@date.nager.at/api/v3/AvailableCountries",
        "https://date.nager.at/api/v2/AvailableCountries",
        "https://date.nager.at/",
        "https:///api/v3/AvailableCountries",
        "",
    ]
    for bad in bad_urls:
        with pytest.raises(store.HolidayError) as info:
            store.fetch_json(bad)
        assert info.value.reason == "invalid_url", bad
    assert len(calls) == 1

    store.fetch_json("https://date.nager.at/api/v3/PublicHolidays/2027/CA", 5)
    assert len(calls) == 2
    assert calls[1]["timeout"] == 5


def test_fetch_json_http_errors(monkeypatch):
    store = submodule("store")
    url = "https://date.nager.at/api/v3/PublicHolidays/2027/XX"

    def raise_http(code, body=b"", reason="Error"):
        def fake_urlopen(request, timeout=0):
            raise urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(body))

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    raise_http(
        404,
        b'{"title":"Unknown country code","status":404,"detail":"The country code provided is invalid or not recognized."}',
    )
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "not recognized" in str(info.value)

    raise_http(
        400,
        b'{"type":"https://tools.ietf.org/html/rfc9110#section-15.5.1","title":"One or more validation errors occurred.","status":400,"errors":{"year":["The value \'abcd\' is not valid."]}}',
    )
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert info.value.status == 400
    assert "validation errors" in str(info.value)
    assert "abcd" in str(info.value)

    raise_http(500, b"")
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert info.value.status == 500
    assert "request failed" in str(info.value)

    raise_http(429, b'{"detail":"Too many requests"}')
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "Too many requests" in str(info.value)

    raise_http(404, b'{"title":"Not Found","status":404,"traceId":"00-abc"}')
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert "Not Found" in str(info.value)

    def raise_url_error(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"
    assert "dns failure" in str(info.value)

    def raise_timeout(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", raise_timeout)
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"


def test_fetch_json_size_cap_and_invalid_json(monkeypatch):
    store = submodule("store")
    url = "https://date.nager.at/api/v3/AvailableCountries"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0: _FakeUrlResponse(b'[{"a": 1, "b": 2}]'),
    )
    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=0: _FakeUrlResponse(b"not json")
    )
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0: _FakeUrlResponse(b"\xff\xfe\x00"),
    )
    with pytest.raises(store.HolidayError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


# ── settings and tool boundaries ──────────────────────────────────────────────


def test_timeout_setting_flows_to_requests(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/AvailableCountries", CA_COUNTRIES),
            ("/PublicHolidays/2027/CA", []),
            ("/NextPublicHolidaysWorldwide", []),
            ("/LongWeekend/2027/CA", []),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path, request_timeout_seconds=35)
    store.countries(services)
    store.list_holidays(services, "CA", year=2027)
    store.next_holidays(services)
    store.long_weekend(services, "CA", year=2027)
    # next_holidays also resolves country names from AvailableCountries (2 calls).
    assert [call["timeout"] for call in fake.calls] == [35, 35, 35, 35, 35]
    assert store._timeout(services) == 35
    assert store._timeout(_services(tmp_path, request_timeout_seconds="oops")) == 20


def test_tool_handlers_map_store_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def fake_404(url, timeout=20):
        raise store.HolidayError(
            "Nager.Date request failed (HTTP 404): The country code provided is invalid "
            "or not recognized.",
            reason="not_found",
            status=404,
        )

    monkeypatch.setattr(store, "fetch_json", fake_404)
    error = tools.handle_list(services, tools.ListParams(country="XX", year=2027))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda url, timeout=20: {"not": "a list"},
    )
    error = tools.handle_countries(services, tools.CountriesParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    def fake_network(url, timeout=20):
        raise store.HolidayError("Nager.Date request failed (network error): down", reason="network_error")

    monkeypatch.setattr(store, "fetch_json", fake_network)
    error = tools.handle_long_weekend(
        services, tools.LongWeekendParams(country="CA", year=2027)
    )
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "network_error"}
