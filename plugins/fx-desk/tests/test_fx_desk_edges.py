"""FX Desk edge tests: fetch_json, HTTP/network failures, CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest
from hermes_sdk.testing import FakeServices, TestHost

from fx_desk_test_support import load_package, submodule

ROWS = [
    {"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 1.4434},
    {"date": "2026-12-31", "base": "USD", "quote": "EUR", "rate": 0.94473},
]
RATE_USD_CAD = {"date": "2026-12-31", "base": "USD", "quote": "CAD", "rate": 1.4434}
RATE_USD_USD = {"date": "2026-12-31", "base": "USD", "quote": "USD", "rate": 1.0}
HISTORY_ROWS = [
    {"date": "2026-12-18", "base": "USD", "quote": "CAD", "rate": 1.4437},
    {"date": "2026-12-21", "base": "USD", "quote": "CAD", "rate": 1.4412},
    {"date": "2026-12-22", "base": "USD", "quote": "CAD", "rate": 1.4355},
    {"date": "2026-12-23", "base": "USD", "quote": "CAD", "rate": 1.4381},
    {"date": "2026-12-24", "base": "USD", "quote": "CAD", "rate": 1.4364},
]


def _query(url: str) -> dict[str, list[str]]:
    return __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs(
        __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(url).query
    )


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {url}")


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


def test_fetch_json_headers_timeout_and_allowlist(monkeypatch):
    store = submodule("store")
    calls = []

    def fake_urlopen(request, timeout=0):
        calls.append({"request": request, "timeout": timeout})
        return _FakeUrlResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    allowed = (
        "https://api.frankfurter.dev/v2/rates?base=USD&quotes=CAD&providers=ecb",
        "https://api.frankfurter.dev/v2/rate/USD/CAD?providers=ecb",
        "https://api.frankfurter.dev/v2/currencies",
    )
    for url in allowed:
        assert store.fetch_json(url, 17) == {"ok": True}
    assert len(calls) == len(allowed)
    for call in calls:
        assert call["timeout"] == 17
        request = call["request"]
        assert request.get_method() == "GET"
        assert request.get_header("User-agent") == "EvaFxDesk/0.1 (contact@example.invalid)"
        assert request.get_header("Accept") == "application/json"

    bad_urls = [
        "http://api.frankfurter.dev/v2/rates",
        "ftp://api.frankfurter.dev/v2/rates",
        "https://api.frankfurter.app/v1/latest?base=USD&symbols=CAD",
        "https://api.frankfurter.dev/v1/latest?base=USD&symbols=CAD",
        "https://api.frankfurter.dev/v2",
        "https://api.frankfurter.dev/v2evil/rates",
        "https://evil.example/v2/rates",
        "https://api.frankfurter.dev.evil.example/v2/rates",
        "https://user:pass@api.frankfurter.dev/v2/rates",
        "https://api.frankfurter.dev:8443/v2/rates",
        "https://api.frankfurter.dev/v2/rates#frag",
        "https:///v2/rates",
        "",
        None,
    ]
    for bad in bad_urls:
        with pytest.raises(store.FxError) as info:
            store.fetch_json(bad)
        assert info.value.reason == "invalid_url", bad
    assert len(calls) == len(allowed)


def test_fetch_json_http_errors_and_error_messages(monkeypatch):
    store = submodule("store")
    url = "https://api.frankfurter.dev/v2/rates?base=USD&quotes=CAD"

    def raise_http(code, body=b"", reason="Error"):
        def fake_urlopen(request, timeout=0):
            raise urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(body))

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    raise_http(404, b'{"message": "not found"}')
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "not found" in str(info.value)

    raise_http(422, b'{"status": 422, "message": "invalid currency: ZZZ"}')
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert info.value.status == 422
    assert "invalid currency: ZZZ" in str(info.value)

    raise_http(422, b'{"status": 422, "message": "ECB doesn\'t quote AED; try base=EUR"}')
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert "ECB doesn't quote AED" in str(info.value)

    raise_http(429, b'{"message": "slow down"}')
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429

    raise_http(400, b'{"message": "bad parameter"}')
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_request"
    assert info.value.status == 400

    raise_http(503, b'{"message": "upstream unavailable"}')
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert info.value.status == 503
    assert "upstream unavailable" in str(info.value)

    raise_http(500, b"plain failure")
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert "plain failure" in str(info.value)

    def raise_url_error(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"
    assert "dns failure" in str(info.value)

    def raise_timeout(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", raise_timeout)
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"


def test_fetch_json_size_cap_and_invalid_json(monkeypatch):
    store = submodule("store")
    url = "https://api.frankfurter.dev/v2/rates"

    def fake_urlopen(request, timeout=0):
        return _FakeUrlResponse(b'{"a": 1, "b": 2}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 1024)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"not json"),
    )
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"\xff\xfe"),
    )
    with pytest.raises(store.FxError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


# ── CLI ───────────────────────────────────────────────────────────────────────


def _router(url, timeout=20):
    store = submodule("store")
    if "/v2/rate/USD/CAD" in url:
        return RATE_USD_CAD
    if "/v2/rate/USD/USD" in url:
        return RATE_USD_USD
    if "/v2/rate/USD/AED" in url:
        raise store.FxError(
            "Frankfurter request failed (HTTP 404): not found", reason="not_found", status=404
        )
    if "/v2/rate/USD/ZZZ" in url:
        raise store.FxError(
            "Frankfurter request failed (HTTP 422): invalid currency: ZZZ",
            reason="not_found",
            status=422,
        )
    query = _query(url)
    if "from" in query:
        return HISTORY_ROWS
    if "quotes" in query:
        wanted = query["quotes"][0].split(",")
        rows = [row for row in ROWS if row["quote"] in wanted]
        if rows:
            return rows
        raise store.FxError("Frankfurter request failed (HTTP 422): invalid currency", reason="not_found", status=422)
    return ROWS


def test_cli_commands_and_error_paths(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", _router)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="fx-desk") as host:
        root = host.run_command("fx", {})
        assert root.status == 0
        assert "Usage: eva fx status" in root.text

        status_text = host.run_command("fx status", {})
        assert status_text.status == 0
        assert "FX desk: keyless" in status_text.text
        assert "ECB reference rates" in status_text.text
        assert "not transaction rates" in status_text.text
        status_json = host.run_command("fx status", {"json": True})
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["provider"] == "ecb"
        assert payload["coverage"]["ecb_currency_count"] == 30
        assert payload["verified"] == "2027-01-02"

        rates_text = host.run_command("fx rates", {"symbols": "CAD,EUR"})
        assert rates_text.status == 0
        assert "USD reference rates" in rates_text.text
        assert "1.4434" in rates_text.text
        assert "0.94473" in rates_text.text

        rates_json = host.run_command(
            "fx rates", {"base": "USD", "symbols": "cad,eur", "json": True}
        )
        assert rates_json.status == 0
        payload = json.loads(rates_json.text)
        assert payload["base"] == "USD"
        assert payload["rates"] == {"CAD": 1.4434, "EUR": 0.94473}

        convert_text = host.run_command("fx convert", ["100", "USD", "CAD"])
        assert convert_text.status == 0
        assert "100.00 USD = 144.34 CAD" in convert_text.text
        assert "1.4434" in convert_text.text
        assert "reference rate only" in convert_text.text.lower()

        convert_json = host.run_command(
            "fx convert",
            {"amount": 12.5, "from_currency": "usd", "to_currency": "cad", "json": True},
        )
        assert convert_json.status == 0
        payload = json.loads(convert_json.text)
        assert payload["result"] == 18.04
        assert payload["from"] == "USD"

        history_text = host.run_command(
            "fx history", ["USD", "CAD", "2026-12-21", "2026-12-24"]
        )
        assert history_text.status == 0
        assert "4 point(s)" in history_text.text
        assert "2026-12-21  1.4412" in history_text.text
        assert "2026-12-18" not in history_text.text

        history_json = host.run_command(
            "fx history",
            {
                "from_currency": "USD",
                "to_currency": "CAD",
                "start_date": "2026-12-21",
                "end_date": "2026-12-24",
                "json": True,
            },
        )
        assert history_json.status == 0
        payload = json.loads(history_json.text)
        assert payload["count"] == 4
        assert payload["points"][-1] == {"date": "2026-12-24", "rate": 1.4364}

        bad_base = host.run_command("fx rates", {"base": "US"})
        assert bad_base.status == 1
        assert bad_base.text.startswith("✗")

        unknown_symbol = host.run_command("fx rates", {"symbols": "ZZZ"})
        assert unknown_symbol.status == 1
        assert unknown_symbol.text.startswith("✗")

        bad_amount = host.run_command("fx convert", ["0", "USD", "CAD"])
        assert bad_amount.status == 1
        assert bad_amount.text.startswith("✗")

        missing_pair = host.run_command("fx convert", ["10", "USD", "AED"])
        assert missing_pair.status == 1
        assert missing_pair.text.startswith("✗")

        bad_range = host.run_command(
            "fx history", ["USD", "CAD", "2026-01-01", "2026-12-31"]
        )
        assert bad_range.status == 1
        assert bad_range.text.startswith("✗")

        bad_date = host.run_command(
            "fx history", ["USD", "CAD", "2027-1-2", "2027-01-05"]
        )
        assert bad_date.status == 1
        assert bad_date.text.startswith("✗")

        same_pair = host.run_command(
            "fx history", ["USD", "USD", "2026-12-21", "2026-12-24"]
        )
        assert same_pair.status == 1
        assert same_pair.text.startswith("✗")


def test_cli_blend_provider_setting_and_empty_history(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")

    def blend_router(url, timeout=20):
        return [{"date": "2027-01-02", "base": "USD", "quote": "CAD", "rate": 1.4419}]

    monkeypatch.setattr(store, "fetch_json", blend_router)
    services = FakeServices(
        profile_home=tmp_path, settings={"provider": "blend", "default_base": "USD"}
    )
    with TestHost(module.plugin, services=services, plugin_id="fx-desk") as host:
        status = host.run_command("fx status", {})
        assert status.status == 0
        assert "blended reference rates" in status.text
        rates = host.run_command("fx rates", {"json": True})
        assert rates.status == 0
        payload = json.loads(rates.text)
        assert payload["provider"] == "blend"
        assert payload["date"] == "2027-01-02"

    monkeypatch.setattr(store, "fetch_json", lambda url, timeout=20: [])
    services2 = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services2, plugin_id="fx-desk") as host:
        empty = host.run_command(
            "fx history", ["USD", "CAD", "2027-01-01", "2027-01-05"]
        )
        assert empty.status == 0
        assert "0 point(s)" in empty.text
        assert "No rates returned" in empty.text


def test_cli_catches_unexpected_exceptions(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    cli = submodule("cli")
    services = FakeServices(profile_home=tmp_path, settings={})

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    with TestHost(module.plugin, services=services, plugin_id="fx-desk") as host:
        result = host.run_command("fx rates", {"symbols": "CAD"})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text

        result = host.run_command("fx convert", ["10", "USD", "CAD"])
        assert result.status == 1
        assert "RuntimeError" in result.text

        result = host.run_command("fx history", ["USD", "CAD", "2026-12-21", "2026-12-24"])
        assert result.status == 1
        assert "RuntimeError" in result.text

    monkeypatch.setattr(
        cli,
        "status",
        lambda services: (_ for _ in ()).throw(RuntimeError("status boom")),
    )
    services2 = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services2, plugin_id="fx-desk") as host:
        result = host.run_command("fx status", {})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text
