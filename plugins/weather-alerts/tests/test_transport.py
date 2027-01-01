"""Offline tests for the weather-alerts HTTP transport (no real network)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from hermes_sdk import HttpError, HttpResponse

from conftest import fixture_json, json_response, submodule


class SequenceHttp:
    """``services.http`` stand-in returning queued outcomes (responses or exceptions)."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def request(self, method, url, *, headers=None, timeout=30.0):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}), "timeout": timeout}
        )
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _transport_for(http, **kwargs):
    transport_mod = submodule("transport")
    return transport_mod.HttpTransport(SimpleNamespace(http=http), **kwargs)


def test_sdk_request_sends_user_agent_accept_and_timeout():
    http = SequenceHttp([json_response({"type": "FeatureCollection", "features": []})])
    transport = _transport_for(http)

    payload = transport.get_json(
        "nws", "https://api.weather.gov/alerts/active?area=NY", allowed_hosts={"api.weather.gov"}
    )

    assert payload == {"type": "FeatureCollection", "features": []}
    call = http.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://api.weather.gov/alerts/active?area=NY"
    assert call["timeout"] == 20.0
    assert call["headers"]["User-Agent"].startswith("EvaWeatherAlerts/0.1")
    assert "github.com/AkitaLabsInc/eva-market" in call["headers"]["User-Agent"]
    assert "application/geo+json" in call["headers"]["Accept"]


def test_custom_headers_override_defaults_but_keep_the_rest():
    http = SequenceHttp([json_response({})])
    transport = _transport_for(http)

    transport.get_json(
        "nws",
        "https://api.weather.gov/x",
        headers={"User-Agent": "custom-agent/1.0"},
        allowed_hosts={"api.weather.gov"},
    )

    headers = http.calls[0]["headers"]
    assert headers["User-Agent"] == "custom-agent/1.0"
    assert "application/geo+json" in headers["Accept"]


def test_sdk_http_errors_become_refused_or_network_fetch_errors():
    transport = _transport_for(SequenceHttp([HttpError("blocked by policy", reason="refused")]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert info.value.kind == "refused"
    assert "blocked by policy" in str(info.value)

    transport = _transport_for(SequenceHttp([HttpError("connection reset", reason="failed")]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert info.value.kind == "network"
    assert "connection reset" in str(info.value)


def test_http_error_status_extracts_nws_problem_detail():
    problem = fixture_json("nws_problem_bad_area.json")
    transport = _transport_for(SequenceHttp([json_response(problem, status=400)]))

    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/alerts/active?area=ZZ")

    error = info.value
    assert error.status == 400 and error.kind == "http" and error.provider == "nws"
    text = str(error)
    assert "nws: HTTP 400" in text
    assert "Does not have a value in the enumeration" in text
    assert "api.weather.gov/alerts/active?area=ZZ" not in text  # URL is not echoed


@pytest.mark.parametrize(
    "status,kind",
    [(404, "not_found"), (403, "refused"), (401, "refused"), (429, "rate_limit"), (500, "http")],
)
def test_status_error_kinds(status, kind):
    transport = _transport_for(SequenceHttp([HttpResponse(status, {}, b"upstream said no")]))
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("eccc", "https://api.weather.gc.ca/collections/weather-alerts/items")
    assert info.value.status == status
    assert info.value.kind == kind


def test_plain_text_error_body_is_clipped_and_redacted():
    transport = _transport_for(
        SequenceHttp([HttpResponse(400, {}, b"token=super-secret-value rejected")]),
        redact=lambda text: text.replace("super-secret-value", "[REDACTED]"),
    )
    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    text = str(info.value)
    assert "super-secret-value" not in text
    assert "[REDACTED]" in text


def test_retry_once_on_503_then_success():
    sleeps = []
    http = SequenceHttp(
        [HttpResponse(503, {}, b"busy"), json_response({"ok": True})]
    )
    transport = _transport_for(http, sleep=sleeps.append)

    assert transport.get_json("nws", "https://api.weather.gov/x") == {"ok": True}
    assert len(http.calls) == 2
    assert sleeps == [0.5]


def test_retry_exhausted_raises_the_last_error():
    sleeps = []
    http = SequenceHttp([HttpResponse(503, {}, b"busy"), HttpResponse(503, {}, b"busy")])
    transport = _transport_for(http, sleep=sleeps.append)

    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert info.value.status == 503
    assert len(http.calls) == 2
    assert sleeps == [0.5]


def test_redirect_response_is_not_followed():
    http = SequenceHttp(
        [HttpResponse(302, {"Location": "https://evil.example/next"}, b"")]
    )
    transport = _transport_for(http)

    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert info.value.status == 302
    assert len(http.calls) == 1


def test_oversized_response_is_refused(monkeypatch):
    transport_mod = submodule("transport")
    monkeypatch.setattr(transport_mod, "MAX_BODY_BYTES", 16)
    transport = _transport_for(SequenceHttp([HttpResponse(200, {}, b"x" * 17)]))

    with pytest.raises(transport_mod.FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert "exceeds" in str(info.value)


def test_non_json_body_raises_parse_error():
    transport = _transport_for(SequenceHttp([HttpResponse(200, {}, b"<html>not json</html>")]))

    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert info.value.kind == "parse"


@pytest.mark.parametrize(
    "url",
    [
        "http://api.weather.gov/alerts/active",
        "https://evil.example/alerts/active",
        "https://api.weather.gov.evil.example/alerts/active",
        "https://user:pass@api.weather.gov/alerts/active",
        "https://api.weather.gov:8443/alerts/active",
        "https://api.weather.gov:443@evil.example/alerts",
        "file:///etc/passwd",
    ],
)
def test_request_refuses_urls_outside_the_allowlist(url):
    http = SequenceHttp([json_response({})])
    transport = _transport_for(http)

    with pytest.raises(submodule("transport").FetchError) as info:
        transport.get_json("nws", url, allowed_hosts={"api.weather.gov"})
    assert info.value.kind == "refused"
    assert http.calls == []


def test_allowed_host_is_case_insensitive_and_ignores_trailing_dot():
    http = SequenceHttp([json_response({"ok": 1})])
    transport = _transport_for(http)
    assert transport.get_json(
        "nws", "https://API.WEATHER.GOV./alerts/active", allowed_hosts={"api.weather.gov"}
    ) == {"ok": 1}


# ── stdlib fallback ────────────────────────────────────────────────────────────


class _FakeUrllibResponse:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self._body = body

    def read(self, n):
        return self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_urllib_fallback_checks_public_address_and_parses_json(monkeypatch):
    transport_mod = submodule("transport")
    checked = []
    seen = {}

    def fake_guard(url):
        checked.append(url)
        return url

    class FakeOpener:
        def open(self, request, timeout=None):
            seen["url"] = request.full_url
            seen["headers"] = dict(request.header_items())
            seen["timeout"] = timeout
            return _FakeUrllibResponse(200, {"Content-Type": "application/json"}, b'{"ok": 1}')

    monkeypatch.setattr(transport_mod, "ensure_public_http_url", fake_guard)
    transport = transport_mod.HttpTransport(None)
    transport._opener = FakeOpener()

    assert transport.get_json("eccc", "https://api.weather.gc.ca/collections/weather-alerts/items") == {
        "ok": 1
    }
    assert checked == ["https://api.weather.gc.ca/collections/weather-alerts/items"]
    assert seen["url"] == "https://api.weather.gc.ca/collections/weather-alerts/items"
    assert seen["timeout"] == 20.0
    lower = {k.lower(): v for k, v in seen["headers"].items()}
    assert lower["user-agent"].startswith("EvaWeatherAlerts/0.1")


def test_urllib_fallback_maps_network_failure_and_http_status(monkeypatch):
    transport_mod = submodule("transport")
    monkeypatch.setattr(transport_mod, "ensure_public_http_url", lambda url: url)

    class FailingOpener:
        def open(self, request, timeout=None):
            raise transport_mod.urllib.error.URLError("dns failure")

    transport = transport_mod.HttpTransport(None)
    transport._opener = FailingOpener()
    with pytest.raises(transport_mod.FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert info.value.kind == "network"
    assert "network error" in str(info.value) and "URLError" in str(info.value)

    class StatusOpener:
        def open(self, request, timeout=None):
            return _FakeUrllibResponse(404, {"Content-Type": "text/plain"}, b"missing")

    transport._opener = StatusOpener()
    with pytest.raises(transport_mod.FetchError) as info:
        transport.get_json("nws", "https://api.weather.gov/x")
    assert info.value.status == 404 and info.value.kind == "not_found"


def test_public_url_guard_rejects_unsafe_targets_offline(monkeypatch):
    transport_mod = submodule("transport")
    guard = transport_mod.ensure_public_http_url

    for bad in (
        "http://93.184.216.34/x",
        "https://user:pw@93.184.216.34/x",
        "https://93.184.216.34:8443/x",
        "https://127.0.0.1/x",
        "https://10.0.0.8/x",
        "https://localhost/x",
        "https://printer.local/x",
        "https:///missing-host",
    ):
        with pytest.raises(ValueError):
            guard(bad)

    assert guard("https://93.184.216.34/x") == "https://93.184.216.34/x"

    monkeypatch.setattr(
        transport_mod.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("93.184.216.34", port))],
    )
    assert guard("https://example.com/alerts") == "https://example.com/alerts"

    monkeypatch.setattr(
        transport_mod.socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (2, 1, 6, "", ("93.184.216.34", port)),
            (2, 1, 6, "", ("10.1.2.3", port)),
        ],
    )
    with pytest.raises(ValueError):
        guard("https://example.com/alerts")


def test_user_agent_constant_is_descriptive():
    assert submodule("transport").DEFAULT_USER_AGENT == (
        "EvaWeatherAlerts/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
    )
