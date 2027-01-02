"""Transport tests: SDK path, retries, body caps, error kinds and the URL guard."""

from __future__ import annotations

import pytest
from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices

from .conftest import FakeHttp, fixture_bytes, json_response, submodule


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
        tmp_path,
        [("GET", "transit.land/api/v2/rest/feeds", lambda url, body: {"feeds": []})],
    )
    transport = _transport(services)
    assert transport.uses_sdk is True
    payload = transport.get_json(
        "Transitland",
        "https://transit.land/api/v2/rest/feeds?limit=1",
        headers={"apikey": "secret-key"},
        allowed_hosts={"transit.land"},
    )
    assert payload == {"feeds": []}
    request = fake.requests[0]
    assert request["method"] == "GET"
    headers = {key.lower(): value for key, value in request["headers"].items()}
    assert headers["user-agent"].startswith("EvaTransit/0.1")
    assert "application/json" in headers["accept"]
    assert headers["apikey"] == "secret-key"


def test_sdk_get_bytes_returns_raw_body_and_headers(tmp_path):
    body = fixture_bytes("stm_vehicles.pb")
    services, _fake = _make_services(
        tmp_path, [("GET", "api.stm.info/pub/od/gtfs-rt/ic/v2/vehiclePositions", body)]
    )
    status, headers, received = _transport(services).get_bytes(
        "STM",
        "https://api.stm.info/pub/od/gtfs-rt/ic/v2/vehiclePositions",
        allowed_hosts={"api.stm.info"},
    )
    assert status == 200
    assert received == body
    assert headers["Content-Type"] == "application/octet-stream"


def test_transport_without_services_does_not_claim_sdk():
    transport = _transport(None)
    assert transport.uses_sdk is False


def test_retry_on_503_then_fetch_error(tmp_path):
    services, fake = _make_services(
        tmp_path, [("GET", "api.stm.info/x", _text_response(b"busy", 503))]
    )
    sleeps: list[float] = []
    transport = _transport(services, sleep=sleeps.append)
    transport_mod = submodule("transport")
    with pytest.raises(transport_mod.FetchError) as info:
        transport.get_json("STM", "https://api.stm.info/x", allowed_hosts={"api.stm.info"})
    err = info.value
    assert err.status == 503
    assert err.kind == "http"
    assert len(fake.requests) == 2
    assert sleeps == [0.5]
    assert "api.stm.info" not in str(err)


def test_429_is_reported_as_rate_limit(tmp_path):
    services, fake = _make_services(
        tmp_path, [("GET", "api.stm.info/x", _text_response(b"slow down", 429))]
    )
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.get_json("STM", "https://api.stm.info/x", allowed_hosts={"api.stm.info"})
    assert info.value.kind == "rate_limit"
    assert len(fake.requests) == 2


def test_status_kinds_for_404_and_403(tmp_path):
    transport_mod = submodule("transport")
    for status, kind in ((404, "not_found"), (403, "refused"), (400, "http")):
        services, _fake = _make_services(
            tmp_path,
            [("GET", "api.stm.info/x", _text_response(b"no", status=status))],
        )
        with pytest.raises(transport_mod.FetchError) as info:
            _transport(services).get_json(
                "STM", "https://api.stm.info/x", allowed_hosts={"api.stm.info"}
            )
        assert info.value.kind == kind
        assert info.value.status == status


def test_oversized_body_is_refused(tmp_path):
    services, _fake = _make_services(
        tmp_path, [("GET", "api.stm.info/x", b"x" * 64)]
    )
    with pytest.raises(Exception) as info:
        _transport(services).get_bytes(
            "STM", "https://api.stm.info/x", allowed_hosts={"api.stm.info"}, max_bytes=32
        )
    assert info.value.kind == "too_large"


def test_invalid_json_response_raises_parse(tmp_path):
    services, _fake = _make_services(
        tmp_path,
        [
            (
                "GET",
                "api.stm.info/x",
                HttpResponse(200, {"Content-Type": "application/json"}, b"not json"),
            )
        ],
    )
    with pytest.raises(Exception) as info:
        _transport(services).get_json(
            "STM", "https://api.stm.info/x", allowed_hosts={"api.stm.info"}
        )
    assert info.value.kind == "parse"


def test_http_client_failure_is_wrapped_as_network(tmp_path):
    services, _fake = _make_services(
        tmp_path, [("GET", "api.stm.info/x", OSError("socket down"))]
    )
    with pytest.raises(Exception) as info:
        _transport(services).get_json(
            "STM", "https://api.stm.info/x", allowed_hosts={"api.stm.info"}
        )
    assert info.value.kind == "network"


def test_error_message_never_echoes_url_or_key(tmp_path):
    services, _fake = _make_services(
        tmp_path,
        [
            (
                "GET",
                "api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/Alerts",
                HttpResponse(
                    401,
                    {"Content-Type": "application/json"},
                    b'{"message": "Invalid API key"}',
                ),
            )
        ],
    )
    with pytest.raises(Exception) as info:
        _transport(services).get_json(
            "GO Transit",
            "https://api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/Alerts?key=super-secret-key",
            allowed_hosts={"api.openmetrolinx.com"},
        )
    message = str(info.value)
    assert "HTTP 401" in message
    assert "Invalid API key" in message
    assert "super-secret-key" not in message
    assert "api.openmetrolinx.com" not in message


def test_redaction_callback_applies_to_error_details(tmp_path):
    services, _fake = _make_services(
        tmp_path,
        [
            (
                "GET",
                "api.stm.info/x",
                HttpResponse(400, {"Content-Type": "text/plain"}, b"bad secret-token here"),
            )
        ],
    )
    transport = _transport(services, redact=lambda text: text.replace("secret-token", "[redacted]"))
    with pytest.raises(Exception) as info:
        transport.get_json("STM", "https://api.stm.info/x", allowed_hosts={"api.stm.info"})
    assert "secret-token" not in str(info.value)
    assert "[redacted]" in str(info.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/x",
        "http://api.stm.info/x",
        "https://user:pass@api.stm.info/x",
        "https://api.stm.info:8443/x",
        "https://localhost/x",
    ],
)
def test_request_allowlist_and_https_rules(tmp_path, url):
    services, fake = _make_services(tmp_path, [("GET", "api.stm.info/x", json_response({}))])
    with pytest.raises(Exception) as info:
        _transport(services).get_bytes("STM", url, allowed_hosts={"api.stm.info"})
    assert info.value.kind == "refused"
    assert fake.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://api.stm.info/x",
        "https://user:secret@api.stm.info/x",
        "https://api.stm.info:8443/x",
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
    url = "https://1.1.1.1/x"
    assert transport_mod.ensure_public_http_url(url) == url
