"""Transport tests: SDK path, retries, body caps, error kinds and the URL guard."""

from __future__ import annotations

import pytest
from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices

from conftest import (
    API_V2,
    LIST_FEED,
    FakeHttp,
    bytes_response,
    fixture_bytes,
    json_response,
    submodule,
)


def _transport(services, **kwargs):
    return submodule("transport").HttpTransport(services, **kwargs)


def _text_response(body: bytes, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, headers={"Content-Type": "text/plain"}, body=body)


def _make_services(tmp_path, routes):
    fake = FakeHttp(routes)
    services = FakeServices(profile_home=tmp_path, http=fake).to_services()
    return services, fake


def test_sdk_get_json_returns_payload_and_sends_headers(tmp_path):
    services, fake = _make_services(
        tmp_path, [("POST", LIST_FEED, lambda url, body: {"recordsTotal": 0, "data": []})]
    )
    transport = _transport(services)
    assert transport.uses_sdk is True
    payload = transport.post_json(
        "Ontario 511",
        "https://511on.ca/List/GetData/Cameras",
        {"draw": 1, "start": 0, "length": 100},
        allowed_hosts={"511on.ca"},
    )
    assert payload == {"recordsTotal": 0, "data": []}
    request = fake.requests[0]
    assert request["method"] == "POST"
    assert request["json"] == {"draw": 1, "start": 0, "length": 100}
    headers = {key.lower(): value for key, value in request["headers"].items()}
    assert headers["user-agent"].startswith("EvaHighwayCameras/0.1")
    assert "application/json" in headers["accept"]
    assert "application/json" in headers["content-type"]


def test_sdk_get_json_returns_payload(tmp_path):
    services, _fake = _make_services(
        tmp_path, [("GET", API_V2, json_response({"ok": True}))]
    )
    payload = _transport(services).get_json(
        "Ontario 511 API", "https://511on.ca/api/v2/get/cameras?key=x", allowed_hosts={"511on.ca"}
    )
    assert payload == {"ok": True}


def test_sdk_get_bytes_returns_raw_body_and_headers(tmp_path):
    body = fixture_bytes("snapshot_455.jpg")
    services, _fake = _make_services(
        tmp_path, [("GET", "/map/Cctv/455", bytes_response(body))]
    )
    status, headers, received = _transport(services).get_bytes(
        "Ontario 511", "https://511on.ca/map/Cctv/455", allowed_hosts={"511on.ca"}
    )
    assert status == 200
    assert received == body
    assert headers["Content-Type"] == "image/jpeg"


def test_transport_without_services_does_not_claim_sdk():
    transport = _transport(None)
    assert transport.uses_sdk is False


def test_retry_on_503_then_fetch_error(tmp_path):
    services, fake = _make_services(tmp_path, [("POST", LIST_FEED, _text_response(b"busy", 503))])
    sleeps: list[float] = []
    transport = _transport(services, sleep=sleeps.append)
    transport_mod = submodule("transport")
    with pytest.raises(transport_mod.FetchError) as info:
        transport.post_json(
            "Ontario 511", "https://511on.ca/List/GetData/Cameras", {}, allowed_hosts={"511on.ca"}
        )
    err = info.value
    assert err.status == 503
    assert err.kind == "http"
    assert len(fake.requests) == 2
    assert sleeps == [0.5]
    assert "511on.ca" not in str(err)


def test_429_is_reported_as_rate_limit(tmp_path):
    services, fake = _make_services(tmp_path, [("POST", LIST_FEED, _text_response(b"slow down", 429))])
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.post_json(
            "Ontario 511", "https://511on.ca/List/GetData/Cameras", {}, allowed_hosts={"511on.ca"}
        )
    assert info.value.kind == "rate_limit"
    assert len(fake.requests) == 2


def test_status_kinds_for_404_and_403(tmp_path):
    transport_mod = submodule("transport")
    for status, kind in ((404, "not_found"), (403, "refused"), (400, "http")):
        services, _fake = _make_services(
            tmp_path,
            [("GET", "/map/Cctv/455", _text_response(b"no", status=status))],
        )
        with pytest.raises(transport_mod.FetchError) as info:
            _transport(services).get_bytes(
                "Ontario 511", "https://511on.ca/map/Cctv/455", allowed_hosts={"511on.ca"}
            )
        assert info.value.kind == kind
        assert info.value.status == status


def test_oversized_body_is_refused(tmp_path):
    services, _fake = _make_services(
        tmp_path, [("GET", "/map/Cctv/455", bytes_response(b"x" * 64))]
    )
    with pytest.raises(Exception) as info:
        _transport(services).get_bytes(
            "Ontario 511",
            "https://511on.ca/map/Cctv/455",
            allowed_hosts={"511on.ca"},
            max_bytes=32,
        )
    assert info.value.kind == "too_large"


def test_invalid_json_response_raises_parse(tmp_path):
    services, _fake = _make_services(
        tmp_path,
        [("POST", LIST_FEED, HttpResponse(200, {"Content-Type": "application/json"}, b"not json"))],
    )
    with pytest.raises(Exception) as info:
        _transport(services).post_json(
            "Ontario 511", "https://511on.ca/List/GetData/Cameras", {}, allowed_hosts={"511on.ca"}
        )
    assert info.value.kind == "parse"


def test_http_client_failure_is_wrapped_as_network(tmp_path):
    services, _fake = _make_services(
        tmp_path, [("POST", LIST_FEED, OSError("socket down"))]
    )
    with pytest.raises(Exception) as info:
        _transport(services).post_json(
            "Ontario 511", "https://511on.ca/List/GetData/Cameras", {}, allowed_hosts={"511on.ca"}
        )
    assert info.value.kind == "network"


def test_error_message_never_echoes_url_or_key(tmp_path):
    services, _fake = _make_services(
        tmp_path,
        [
            (
                "GET",
                API_V2,
                HttpResponse(
                    400,
                    {"Content-Type": "application/xml"},
                    b"<Error><Message>Invalid Key</Message></Error>",
                ),
            )
        ],
    )
    with pytest.raises(Exception) as info:
        _transport(services).get_json(
            "Ontario 511 API",
            "https://511on.ca/api/v2/get/cameras?key=super-secret-key&format=json",
            allowed_hosts={"511on.ca"},
        )
    message = str(info.value)
    assert "HTTP 400" in message
    assert "Invalid Key" in message
    assert "super-secret-key" not in message
    assert "511on.ca" not in message


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/map/Cctv/455",
        "http://511on.ca/map/Cctv/455",
        "https://user:pass@511on.ca/map/Cctv/455",
        "https://511on.ca:8443/map/Cctv/455",
        "https://localhost/map/Cctv/455",
    ],
)
def test_request_allowlist_and_https_rules(tmp_path, url):
    services, fake = _make_services(tmp_path, [("GET", "map/Cctv/455", bytes_response(b"x"))])
    with pytest.raises(Exception) as info:
        _transport(services).get_bytes("Ontario 511", url, allowed_hosts={"511on.ca"})
    assert info.value.kind == "refused"
    assert fake.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://511on.ca/x",
        "https://user:secret@511on.ca/x",
        "https://511on.ca:8443/x",
        "http://127.0.0.1/x",
        "http://localhost/x",
        "http://10.1.2.3/x",
        "http://host.local/x",
    ],
)
def test_public_address_guard_rejects_unsafe_urls(url):
    transport_mod = submodule("transport")
    with pytest.raises(ValueError):
        transport_mod.ensure_public_http_url(url)


def test_public_address_guard_accepts_public_ip_literal():
    transport_mod = submodule("transport")
    url = "https://1.1.1.1/map/Cctv/455"
    assert transport_mod.ensure_public_http_url(url) == url
