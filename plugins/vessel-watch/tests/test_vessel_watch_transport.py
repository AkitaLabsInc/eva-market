"""Vessel Watch offline transport tests: fetch_json request shape, errors, redaction."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from vessel_watch_test_support import submodule

KEY = "abcdefabcdefabcdefabcdefabcdefabcdefabcd"
API_URL = "https://services.marinetraffic.com/api/shipsearch/{KEY}?protocol=jsono".replace(
    "{KEY}", KEY
)


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.body = body
        self.status = status

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self.body
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(url: str, code: int, body: bytes = b"", headers=None):
    return urllib.error.HTTPError(
        url, code, "error", headers or {}, io.BytesIO(body)
    )


def _services(tmp_path):
    return FakeServices(
        profile_home=tmp_path, settings={"marinetraffic_api_key": KEY}
    ).to_services()


def test_fetch_json_request_shape_headers_and_timeout(monkeypatch):
    store = submodule("store")
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append((request, timeout))
        return FakeResponse(json.dumps([{"SHIPNAME": "QUEEN MARY 2"}]).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    data = store.fetch_json(API_URL, timeout=12.5)
    assert data == [{"SHIPNAME": "QUEEN MARY 2"}]
    request, timeout = calls[0]
    assert request.full_url == API_URL
    assert request.get_method() == "GET"
    assert request.get_header("User-agent") == store.USER_AGENT
    assert request.get_header("Accept") == "application/json"
    assert timeout == 12.5


def test_fetch_json_refuses_non_https_or_foreign_hosts(monkeypatch):
    store = submodule("store")

    def forbidden(*args, **kwargs):
        raise AssertionError("urlopen must not be called for a refused URL")

    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    bad_urls = [
        "http://services.marinetraffic.com/api/shipsearch/x?protocol=jsono",
        "https://example.com/api/shipsearch/x?protocol=jsono",
        "https://services.marinetraffic.com.evil.test/api/shipsearch/x",
        f"https://user:pass@services.marinetraffic.com/api/shipsearch/{KEY}",
        "file:///etc/passwd",
    ]
    for url in bad_urls:
        with pytest.raises(store.VesselError) as exc:
            store.fetch_json(url)
        assert exc.value.reason == "invalid_url", url


def test_fetch_json_http_401_json_error_redacts_key(monkeypatch):
    store = submodule("store")
    body = json.dumps(
        {
            "errors": [
                {"code": "10", "detail": f"SERVICE KEY NOT FOUND ({KEY})"}
            ]
        }
    ).encode()

    def fake_urlopen(request, timeout=None):
        raise _http_error(request.full_url, 401, body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL, timeout=15, redact=(KEY,))
    err = exc.value
    assert err.reason == "auth"
    assert err.status == 401
    assert err.code == "10"
    assert "SERVICE KEY NOT FOUND" in str(err)
    assert KEY not in str(err)
    assert "[REDACTED]" in str(err)


def test_fetch_json_maps_403_429_and_500(monkeypatch):
    store = submodule("store")

    def raise_for(code, body=b"", headers=None):
        def fake_urlopen(request, timeout=None):
            raise _http_error(request.full_url, code, body, headers)

        return fake_urlopen

    monkeypatch.setattr(urllib.request, "urlopen", raise_for(403, b"forbidden area"))
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL)
    assert exc.value.reason == "forbidden" and exc.value.status == 403
    assert "forbidden area" in str(exc.value)

    body = json.dumps({"errors": [{"code": "1r", "detail": "TOO MANY REQUESTS"}]}).encode()
    monkeypatch.setattr(
        urllib.request, "urlopen", raise_for(429, body, {"Retry-After": "30"})
    )
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL)
    assert exc.value.reason == "rate_limited"
    assert exc.value.status == 429
    assert exc.value.code == "1r"
    assert exc.value.retry_after == 30
    assert "TOO MANY REQUESTS" in str(exc.value)

    monkeypatch.setattr(urllib.request, "urlopen", raise_for(500, b"upstream exploded"))
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL)
    assert exc.value.reason == "http_error" and exc.value.status == 500
    assert "upstream exploded" in str(exc.value)


def test_fetch_json_parses_xml_error_body(monkeypatch):
    store = submodule("store")
    body = (
        b'<?xml version="1.0"?><RESPONSE><STATUS>'
        b'<ERROR CODE="1a" DESCRIPTION="INVALID KEY"/></STATUS></RESPONSE>'
    )

    def fake_urlopen(request, timeout=None):
        raise _http_error(request.full_url, 401, body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL, redact=(KEY,))
    err = exc.value
    assert err.reason == "auth"
    assert err.code == "1a"
    assert "INVALID KEY" in str(err)


def test_fetch_json_network_error_redacts_key(monkeypatch):
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError(f"timed out fetching {KEY}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL, redact=(KEY,))
    err = exc.value
    assert err.reason == "network_error"
    assert KEY not in str(err)
    assert "[REDACTED]" in str(err)


def test_fetch_json_rejects_invalid_json_and_oversized_bodies(monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL)
    assert exc.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 16)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * 17),
    )
    with pytest.raises(store.VesselError) as exc:
        store.fetch_json(API_URL)
    assert exc.value.reason == "response_too_large"


def test_provider_errors_in_200_payload_become_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    body = json.dumps(
        {"errors": [{"code": "1r", "detail": f"TOO MANY REQUESTS for key {KEY}"}]}
    ).encode()
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(body),
    )
    result = tools.handle_lookup(_services(tmp_path), tools.LookupParams(query="Queen Mary"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "provider_error"
    assert result.details["code"] == "1r"
    assert "TOO MANY REQUESTS" in result.message
    assert KEY not in result.message
    assert "[REDACTED]" in result.message


def test_rows_from_payload_accepts_list_data_wrapper_and_single_row():
    store = submodule("store")
    assert store._rows_from_payload([{"MMSI": "1"}], context="shipsearch") == [
        {"MMSI": "1"}
    ]
    assert store._rows_from_payload(
        {"DATA": [{"MMSI": "2", "LAT": "50.0"}]}, context="exportvessels"
    ) == [{"MMSI": "2", "LAT": "50.0"}]
    assert store._rows_from_payload(
        {"MMSI": "3", "SHIPNAME": "ONE"}, context="shipsearch"
    ) == [{"MMSI": "3", "SHIPNAME": "ONE"}]
    with pytest.raises(store.VesselError) as exc:
        store._rows_from_payload({"unexpected": True}, context="shipsearch")
    assert exc.value.reason == "invalid_response"
