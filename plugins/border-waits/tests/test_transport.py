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


def test_network_error_is_retried():
    from hermes_sdk import HttpError

    calls = {"n": 0}

    def flaky(_url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise HttpError("The request failed (ConnectTimeout)", reason="ConnectTimeout")
        return 200, cbp_body()

    services, fake = make_services(routes=[("bwt.cbp.gov", flaky)])
    sleeps: list[float] = []
    transport = _transport(services, sleep=sleeps.append)
    status, _headers, body = transport.get(
        "https://bwt.cbp.gov/api/waittimes", source="cbp", allowed_hosts={"bwt.cbp.gov"}
    )
    assert status == 200 and body == cbp_body()
    assert calls["n"] == 2 and sleeps == [0.5]


def test_socks_proxy_parsing():
    parse = submodule("transport")._parse_socks_proxy
    assert parse("") is None
    assert parse(None) is None
    assert parse("127.0.0.1:9050") == ("127.0.0.1", 9050)
    assert parse("socks5h://localhost:9050") == ("localhost", 9050)
    assert parse("nonsense") is None
    assert parse("https://127.0.0.1:9050") is None


def test_socks_once_through_fake_proxy(monkeypatch):
    import socket
    import threading

    transport_mod = submodule("transport")
    monkeypatch.setattr(transport_mod, "ensure_public_http_url", lambda url: url)

    origin = socket.socket()
    origin.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    origin.bind(("127.0.0.1", 0))
    origin.listen(1)
    origin_port = origin.getsockname()[1]

    def serve_origin():
        conn, _ = origin.accept()
        conn.recv(65536)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nvia-socks")
        conn.close()
        origin.close()

    proxy = socket.socket()
    proxy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    proxy.bind(("127.0.0.1", 0))
    proxy.listen(1)
    proxy_port = proxy.getsockname()[1]

    def serve_proxy():
        conn, _ = proxy.accept()
        greeting = conn.recv(3)
        assert greeting == b"\x05\x01\x00"
        conn.sendall(b"\x05\x00")
        head = conn.recv(4)
        assert head[:3] == b"\x05\x01\x00"
        atyp = head[3]
        if atyp == 0x01:
            conn.recv(4)
        elif atyp == 0x03:
            length = conn.recv(1)[0]
            conn.recv(length)
        conn.recv(2)
        conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
        upstream = socket.create_connection(("127.0.0.1", origin_port), timeout=5)
        threading.Thread(target=_pump, args=(conn, upstream), daemon=True).start()
        _pump(upstream, conn)
        proxy.close()

    def _pump(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    threading.Thread(target=serve_origin, daemon=True).start()
    threading.Thread(target=serve_proxy, daemon=True).start()
    transport = _transport(None, socks_proxy="127.0.0.1:%d" % proxy_port)
    assert transport.uses_sdk is False
    status, headers, body = transport.get(
        "http://origin.example/data", source="test", allowed_hosts={"origin.example"}
    )
    assert status == 200 and body == b"via-socks"
