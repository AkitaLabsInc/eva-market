"""Transport tests: SDK path, retries, redirects, body cap and the public-address guard."""

from __future__ import annotations

import pytest

from conftest import cbp_body, make_services, submodule


def _transport(services, **kwargs):
    return submodule("transport").HttpTransport(services, **kwargs)


def test_sdk_get_returns_status_headers_body():
    services, fake = make_services()
    transport = _transport(services)
    assert transport.uses_sdk is True
    status, headers, body = transport.get(
        "https://bwt.cbp.gov/api/waittimes", source="cbp", allowed_hosts={"bwt.cbp.gov"}
    )
    assert status == 200
    assert body == cbp_body()
    assert "content-type" in headers
    assert len(fake.requests) == 1


def test_transport_without_services_does_not_claim_sdk():
    assert _transport(None).uses_sdk is False


def test_retry_on_503_then_fetch_error_does_not_leak_url():
    services, fake = make_services(routes=[("bwt.cbp.gov", (503, b"busy"))])
    sleeps: list[float] = []
    transport = _transport(services, sleep=sleeps.append)
    with pytest.raises(Exception) as info:
        transport.get("https://bwt.cbp.gov/api/waittimes", source="cbp",
                      allowed_hosts={"bwt.cbp.gov"})
    err = info.value
    assert isinstance(err, submodule("transport").FetchError)
    assert err.status == 503
    assert err.kind == "http"
    assert len(fake.requests) == 2  # one attempt plus one retry
    assert sleeps == [0.5]
    assert "bwt.cbp.gov" not in str(err)


def test_non_retry_status_raises_after_one_attempt():
    services, fake = make_services(routes=[("bwt.cbp.gov", (404, b"nope"))])
    sleeps: list[float] = []
    transport = _transport(services, sleep=sleeps.append)
    with pytest.raises(Exception) as info:
        transport.get("https://bwt.cbp.gov/api/waittimes", source="cbp")
    assert info.value.kind == "http"
    assert info.value.status == 404
    assert len(fake.requests) == 1
    assert sleeps == []


def test_429_is_reported_as_rate_limit():
    services, fake = make_services(routes=[("bwt.cbp.gov", (429, b"slow down"))])
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.get("https://bwt.cbp.gov/api/waittimes", source="cbp")
    assert info.value.kind == "rate_limit"
    assert len(fake.requests) == 2


def test_same_host_redirect_is_followed():
    calls = {"n": 0}

    def route(_url):
        calls["n"] += 1
        if calls["n"] == 1:
            return 302, b"", {"Location": "/api/v2/waittimes"}
        return 200, cbp_body()

    services, fake = make_services(routes=[("bwt.cbp.gov", route)])
    transport = _transport(services, sleep=lambda _s: None)
    status, _headers, body = transport.get(
        "https://bwt.cbp.gov/api/waittimes", source="cbp", allowed_hosts={"bwt.cbp.gov"}
    )
    assert status == 200
    assert body == cbp_body()
    assert len(fake.requests) == 2
    assert fake.requests[1][1].endswith("/api/v2/waittimes")


def test_cross_host_redirect_is_refused():
    services, fake = make_services(
        routes=[("bwt.cbp.gov", (302, b"", {"Location": "https://evil.example/steal"}))]
    )
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.get("https://bwt.cbp.gov/api/waittimes", source="cbp",
                      allowed_hosts={"bwt.cbp.gov"})
    assert info.value.kind == "refused"
    assert len(fake.requests) == 1


def test_redirect_loop_is_bounded():
    services, fake = make_services(
        routes=[("bwt.cbp.gov", (302, b"", {"Location": "/loop"}))]
    )
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.get("https://bwt.cbp.gov/api/waittimes", source="cbp",
                      allowed_hosts={"bwt.cbp.gov"})
    assert info.value.kind == "redirect"
    assert len(fake.requests) == 3  # initial + two hops, then too many redirects


def test_oversized_body_is_refused(monkeypatch):
    services, _fake = make_services()
    transport_mod = submodule("transport")
    monkeypatch.setattr(transport_mod, "MAX_BODY_BYTES", 32)
    transport = transport_mod.HttpTransport(services)
    with pytest.raises(Exception) as info:
        transport.get("https://bwt.cbp.gov/api/waittimes", source="cbp")
    assert info.value.kind == "too_large"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://bwt.cbp.gov/api/waittimes",
        "https://user:secret@bwt.cbp.gov/api/waittimes",
        "https://bwt.cbp.gov:8443/api/waittimes",
        "http://127.0.0.1/api/waittimes",
        "http://localhost/api/waittimes",
        "http://10.1.2.3/api/waittimes",
        "http://host.local/api/waittimes",
    ],
)
def test_public_address_guard_rejects_unsafe_urls(url):
    transport_mod = submodule("transport")
    with pytest.raises(ValueError):
        transport_mod.ensure_public_http_url(url)


def test_public_address_guard_accepts_public_ip_literal():
    transport_mod = submodule("transport")
    url = "https://1.1.1.1/api/waittimes"
    assert transport_mod.ensure_public_http_url(url) == url
