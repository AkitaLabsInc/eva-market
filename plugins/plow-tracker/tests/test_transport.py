"""Offline tests for the plow-tracker HTTP transport (no real network)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from hermes_sdk import HttpError, HttpResponse

from conftest import json_response, submodule


class SequenceHttp:
    """``services.http`` stand-in returning queued outcomes (responses or exceptions)."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "content": content,
                "auth": auth,
                "timeout": timeout,
            }
        )
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _transport_for(http, **kwargs):
    transport_mod = submodule("transport")
    return transport_mod.HttpTransport(SimpleNamespace(http=http), **kwargs)


def test_sdk_get_sends_user_agent_accept_and_timeout():
    http = SequenceHttp([json_response({"ok": True})])
    transport = _transport_for(http)

    payload = transport.get_json(
        "portal config",
        "https://notl.focus511.com/2235/portal-config-135.json",
        allowed_hosts={"notl.focus511.com"},
    )

    assert payload == {"ok": True}
    call = http.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://notl.focus511.com/2235/portal-config-135.json"
    assert call["timeout"] == 20.0
    assert call["content"] is None
    assert call["headers"]["User-Agent"].startswith("EvaPlowTracker/0.1")
    assert "github.com/AkitaLabsInc/eva-market" in call["headers"]["User-Agent"]
    assert "application/json" in call["headers"]["Accept"]


def test_sdk_post_sends_empty_body_and_json_headers():
    http = SequenceHttp([json_response({"config": {"cie_no": 2235}})])
    transport = _transport_for(http)

    payload = transport.post_json(
        "portal discovery",
        "https://notl.focus511.com/ajax/pfp_handler",
        allowed_hosts={"notl.focus511.com"},
    )

    assert payload == {"config": {"cie_no": 2235}}
    call = http.calls[0]
    assert call["method"] == "POST"
    assert call["content"] == b""
    assert call["auth"] is None
    assert call["headers"]["User-Agent"].startswith("EvaPlowTracker/0.1")


def test_custom_headers_override_defaults_but_keep_the_rest():
    http = SequenceHttp([json_response({})])
    transport = _transport_for(http)

    transport.get_json(
        "portal config",
        "https://notl.focus511.com/x",
        headers={"User-Agent": "custom-agent/1.0"},
        allowed_hosts={"notl.focus511.com"},
    )

    headers = http.calls[0]["headers"]
    assert headers["User-Agent"] == "custom-agent/1.0"
    assert "application/json" in headers["Accept"]


def test_sdk_http_errors_become_refused_or_network_fetch_errors():
    transport = _transport_for(SequenceHttp([HttpError("blocked by policy", reason="refused")]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("portal config", "https://notl.focus511.com/x")
    assert info.value.kind == "refused"
    assert "blocked by policy" in str(info.value)

    transport = _transport_for(SequenceHttp([HttpError("connection reset", reason="failed")]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("portal config", "https://notl.focus511.com/x")
    assert info.value.kind == "network"
    assert "connection reset" in str(info.value)


@pytest.mark.parametrize(
    "status,kind",
    [(404, "not_found"), (403, "refused"), (401, "refused"), (429, "rate_limit"), (500, "http"), (302, "http")],
)
def test_status_error_kinds(status, kind):
    transport = _transport_for(SequenceHttp([HttpResponse(status, {}, b"upstream said no")]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("portal map", "https://notl.focus511.com/x")
    assert info.value.status == status
    assert info.value.kind == kind
    assert f"portal map: HTTP {status}" in str(info.value)


@pytest.mark.parametrize(
    "body,detail",
    [
        (b'{"detail": "missing portal"}', "missing portal"),
        (b'{"message": "service unavailable"}', "service unavailable"),
        (b'{"error": "disabled"}', "disabled"),
        (b'{"title": "bad request"}', "bad request"),
    ],
)
def test_json_error_body_detail_is_extracted(body, detail):
    transport = _transport_for(SequenceHttp([HttpResponse(400, {}, body)]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.post_json("portal discovery", "https://notl.focus511.com/ajax/pfp_handler")
    assert detail in str(info.value)
    assert info.value.kind == "http"


def test_plain_text_error_body_is_clipped_and_redacted():
    transport = _transport_for(
        SequenceHttp([HttpResponse(400, {}, b"token=super-secret-value rejected")]),
        redact=lambda text: text.replace("super-secret-value", "[REDACTED]"),
    )
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("portal config", "https://notl.focus511.com/x")
    text = str(info.value)
    assert "super-secret-value" not in text
    assert "[REDACTED]" in text
    assert len(text) < 260


def test_non_json_response_becomes_parse_error():
    transport = _transport_for(SequenceHttp([HttpResponse(200, {}, b"<html>not json</html>")]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("portal config", "https://notl.focus511.com/x")
    assert info.value.kind == "parse"
    assert "not valid JSON" in str(info.value)
    assert info.value.status is None


def test_retries_503_then_returns_success():
    sleeps = []
    http = SequenceHttp(
        [HttpResponse(503, {}, b"busy"), json_response({"ok": True})]
    )
    transport = _transport_for(http, sleep=sleeps.append, max_attempts=2)

    out = transport.post_json("portal discovery", "https://notl.focus511.com/ajax/pfp_handler")

    assert out == {"ok": True}
    assert len(http.calls) == 2
    assert sleeps == [0.5]


def test_does_not_retry_non_retryable_status():
    sleeps = []
    http = SequenceHttp([HttpResponse(500, {}, b"boom"), json_response({"ok": True})])
    transport = _transport_for(http, sleep=sleeps.append, max_attempts=2)

    with pytest.raises(submodule("transport").FetchError):
        transport.get_json("portal config", "https://notl.focus511.com/x")

    assert len(http.calls) == 1
    assert sleeps == []


def test_max_attempts_one_disables_retry():
    sleeps = []
    http = SequenceHttp([HttpResponse(503, {}, b"busy"), json_response({"ok": True})])
    transport = _transport_for(http, sleep=sleeps.append, max_attempts=1)
    with pytest.raises(submodule("transport").FetchError):
        transport.get_json("portal config", "https://notl.focus511.com/x")
    assert len(http.calls) == 1
    assert sleeps == []


def test_response_larger_than_cap_is_refused(monkeypatch):
    transport_mod = submodule("transport")
    monkeypatch.setattr(transport_mod, "MAX_BODY_BYTES", 16)
    transport = _transport_for(SequenceHttp([HttpResponse(200, {}, b"x" * 17)]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("portal config", "https://notl.focus511.com/x")
    assert info.value.kind == "http"
    assert "exceeds 16 bytes" in str(info.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://notl.focus511.com/2235/portal-config-135.json",
        "https://user:pass@notl.focus511.com/2235/portal-config-135.json",
        "https://notl.focus511.com:8443/2235/portal-config-135.json",
        "ftp://notl.focus511.com/2235/portal-config-135.json",
        "not a url",
        "https://[broken",
    ],
)
def test_url_checks_refuse_non_https_credentialed_and_nonstandard_urls(url):
    transport = _transport_for(SequenceHttp([json_response({})]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json(
            "portal config", url, allowed_hosts={"notl.focus511.com"}
        )
    assert info.value.kind == "refused"


def test_host_not_in_allow_list_is_refused():
    http = SequenceHttp([json_response({})])
    transport = _transport_for(http)

    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json(
            "portal config",
            "https://evil.example/2235/portal-config-135.json",
            allowed_hosts={"notl.focus511.com"},
        )

    assert info.value.kind == "refused"
    assert "allow-list" in str(info.value)
    assert http.calls == []


@pytest.mark.parametrize(
    "url,message",
    [
        ("http://notl.focus511.com/x", "only https URLs are allowed"),
        ("https://user:pass@notl.focus511.com/x", "credentials are not allowed"),
        ("https://notl.focus511.com:8443/x", "standard HTTPS port"),
        ("https://localhost/x", "host must be a public address"),
        ("https://127.0.0.1/x", "private addresses are blocked"),
        ("https://10.1.2.3/x", "private addresses are blocked"),
        ("http://example.com", "only https URLs are allowed"),
    ],
)
def test_urllib_public_address_guard(url, message):
    transport_mod = submodule("transport")
    with pytest.raises(ValueError) as info:
        transport_mod.ensure_public_http_url(url)
    assert message in str(info.value)


def test_urllib_public_address_guard_accepts_public_ip_literal():
    transport_mod = submodule("transport")
    assert transport_mod.ensure_public_http_url("https://93.184.216.34/x") == (
        "https://93.184.216.34/x"
    )


def test_sdk_unexpected_exception_becomes_network_error():
    class Exploding:
        def request(self, *args, **kwargs):
            raise RuntimeError("socket blew up")

    transport = _transport_for(Exploding())
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("portal config", "https://notl.focus511.com/x")
    assert info.value.kind == "network"
    assert "RuntimeError" in str(info.value)
