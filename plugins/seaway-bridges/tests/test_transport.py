"""Transport tests: SDK path, retries, redirects, body cap and the public-address guard."""

from __future__ import annotations

import pytest

from conftest import group_html, make_services, submodule

SCT_URL = "https://seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgeSCT"
HOSTS = frozenset({"seaway-greatlakes.com", "www.seaway-greatlakes.com"})


def _transport(services, **kwargs):
    return submodule("transport").HttpTransport(services, **kwargs)


def test_sdk_get_returns_status_headers_body():
    services, fake = make_services()
    transport = _transport(services)
    assert transport.uses_sdk is True
    status, headers, body = transport.get(SCT_URL, source="st-catharines-thorold",
                                          allowed_hosts=HOSTS)
    assert status == 200
    assert body == group_html("st-catharines-thorold")
    assert "content-type" in headers
    assert len(fake.requests) == 1
    assert fake.requests[0][0] == "GET"
    assert fake.requests[0][1] == SCT_URL


def test_sdk_request_sends_html_user_agent_and_accepts_html():
    services, fake = make_services()
    transport = _transport(services)
    transport.get(SCT_URL, source="st-catharines-thorold", allowed_hosts=HOSTS)
    headers = fake.request_headers[0]
    assert "EvaSeawayBridges" in headers["User-Agent"]
    assert "text/html" in headers["Accept"]


def test_transport_without_services_does_not_claim_sdk():
    assert _transport(None).uses_sdk is False


def test_retry_on_503_then_fetch_error_does_not_leak_url():
    services, fake = make_services(routes=[("key=BridgeSCT", (503, b"busy"))])
    sleeps: list[float] = []
    transport = _transport(services, sleep=sleeps.append)
    with pytest.raises(Exception) as info:
        transport.get(SCT_URL, source="st-catharines-thorold", allowed_hosts=HOSTS)
    err = info.value
    assert isinstance(err, submodule("transport").FetchError)
    assert err.status == 503
    assert err.kind == "http"
    assert len(fake.requests) == 2  # one attempt plus one retry
    assert sleeps == [0.5]
    assert "seaway-greatlakes.com" not in str(err)
    assert "BridgeSCT" not in str(err)


def test_non_retry_status_raises_after_one_attempt():
    services, fake = make_services(routes=[("key=BridgeSCT", (404, b"nope"))])
    sleeps: list[float] = []
    transport = _transport(services, sleep=sleeps.append)
    with pytest.raises(Exception) as info:
        transport.get(SCT_URL, source="st-catharines-thorold")
    assert info.value.kind == "http"
    assert info.value.status == 404
    assert len(fake.requests) == 1
    assert sleeps == []


def test_429_is_reported_as_rate_limit():
    services, fake = make_services(routes=[("key=BridgeSCT", (429, b"slow down"))])
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.get(SCT_URL, source="st-catharines-thorold")
    assert info.value.kind == "rate_limit"
    assert len(fake.requests) == 2


def test_same_host_redirect_is_followed():
    calls = {"n": 0}

    def route(_url):
        calls["n"] += 1
        if calls["n"] == 1:
            return 302, b"", {"Location": "/bridgestatus/detailsnai?key=BridgePC"}
        return 200, group_html("port-colborne")

    services, fake = make_services(routes=[("seaway-greatlakes.com", route)])
    transport = _transport(services, sleep=lambda _s: None)
    status, _headers, body = transport.get(
        "https://seaway-greatlakes.com/old-bridge-page?key=BridgeSCT",
        source="port-colborne",
        allowed_hosts=HOSTS,
    )
    assert status == 200
    assert body == group_html("port-colborne")
    assert len(fake.requests) == 2
    assert fake.requests[1][1] == "https://seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgePC"


def test_www_redirect_is_allowed_when_both_hosts_are_allowlisted():
    calls = {"n": 0}

    def route(_url):
        calls["n"] += 1
        if calls["n"] == 1:
            return 301, b"", {"Location": "https://www.seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgeSCT"}
        return 200, group_html("st-catharines-thorold")

    services, fake = make_services(routes=[("seaway-greatlakes.com", route)])
    transport = _transport(services, sleep=lambda _s: None)
    status, _headers, _body = transport.get(SCT_URL, source="st-catharines-thorold", allowed_hosts=HOSTS)
    assert status == 200
    assert len(fake.requests) == 2
    assert fake.requests[1][1].startswith("https://www.seaway-greatlakes.com/")


def test_cross_host_redirect_is_refused():
    services, fake = make_services(
        routes=[("key=BridgeSCT", (302, b"", {"Location": "https://evil.example/steal"}))]
    )
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.get(SCT_URL, source="st-catharines-thorold", allowed_hosts=HOSTS)
    assert info.value.kind == "refused"
    assert len(fake.requests) == 1


def test_redirect_loop_is_bounded():
    services, fake = make_services(
        routes=[("key=BridgeSCT", (302, b"", {"Location": "/loop?key=BridgeSCT"}))]
    )
    transport = _transport(services, sleep=lambda _s: None)
    with pytest.raises(Exception) as info:
        transport.get(SCT_URL, source="st-catharines-thorold", allowed_hosts=HOSTS)
    assert info.value.kind == "redirect"
    assert len(fake.requests) == 3  # initial + two hops, then too many redirects


def test_oversized_body_is_refused(monkeypatch):
    services, _fake = make_services()
    transport_mod = submodule("transport")
    monkeypatch.setattr(transport_mod, "MAX_BODY_BYTES", 32)
    transport = transport_mod.HttpTransport(services)
    with pytest.raises(Exception) as info:
        transport.get(SCT_URL, source="st-catharines-thorold")
    assert info.value.kind == "too_large"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://seaway-greatlakes.com/bridgestatus/",
        "https://user:secret@seaway-greatlakes.com/bridgestatus/",
        "https://seaway-greatlakes.com:8443/bridgestatus/",
        "http://127.0.0.1/bridgestatus/",
        "http://localhost/bridgestatus/",
        "http://10.1.2.3/bridgestatus/",
        "http://host.local/bridgestatus/",
    ],
)
def test_public_address_guard_rejects_unsafe_urls(url):
    transport_mod = submodule("transport")
    with pytest.raises(ValueError):
        transport_mod.ensure_public_http_url(url)


def test_public_address_guard_accepts_public_ip_literal():
    transport_mod = submodule("transport")
    url = "https://1.1.1.1/bridgestatus/"
    assert transport_mod.ensure_public_http_url(url) == url
