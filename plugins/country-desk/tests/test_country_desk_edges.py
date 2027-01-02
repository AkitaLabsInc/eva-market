"""Country Desk edge tests: fetch_json, HTTP/network failures, CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest
from hermes_sdk.testing import FakeServices, TestHost

from country_desk_test_support import load_package, submodule

COUNTRIES = [
    {
        "name": {"common": "Canada", "official": "Canada"},
        "cca2": "CA",
        "cca3": "CAN",
        "ccn3": "124",
        "capital": ["Ottawa"],
        "region": "Americas",
        "subregion": "North America",
        "population": 41651653,
        "area": 9984670,
        "languages": {"eng": "English", "fra": "French"},
        "currencies": {"CAD": {"name": "Canadian dollar", "symbol": "$"}},
        "timezones": ["UTC-05:00"],
        "borders": ["USA"],
        "flags": {"png": "https://flagcdn.com/w320/ca.png", "svg": "https://flagcdn.com/ca.svg"},
        "maps": {"googleMaps": "https://goo.gl/maps/ca"},
        "latlng": [60, -95],
        "idd": {"root": "+1", "suffixes": [""]},
        "car": {"side": "right"},
    },
    {
        "name": {"common": "France", "official": "French Republic"},
        "cca2": "FR",
        "cca3": "FRA",
        "ccn3": "250",
        "capital": ["Paris"],
        "region": "Europe",
        "subregion": "Western Europe",
        "population": 68000000,
        "area": 551695,
        "languages": {"fra": "French"},
        "currencies": {"EUR": {"name": "Euro", "symbol": "€"}},
        "timezones": ["UTC+01:00"],
        "borders": ["DEU"],
        "flags": {"png": "https://flagcdn.com/w320/fr.png"},
        "maps": {"googleMaps": "https://goo.gl/maps/fr"},
        "latlng": [46, 2],
        "idd": {"root": "+3", "suffixes": ["3"]},
        "car": {"side": "right"},
    },
]

POSTAL_US_90210 = {
    "country": "United States",
    "country abbreviation": "US",
    "post code": "90210",
    "places": [
        {
            "place name": "Beverly Hills",
            "longitude": "-118.4065",
            "latitude": "34.0901",
            "state": "California",
            "state abbreviation": "CA",
        }
    ],
}

POSTAL_CA_M5V = {
    "country": "Canada",
    "country abbreviation": "CA",
    "post code": "M5V",
    "places": [
        {
            "place name": "Downtown Toronto",
            "longitude": "-79.3686",
            "latitude": "43.6525",
            "state": "Ontario",
            "state abbreviation": "ON",
        }
    ],
}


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
        store.DATASET_URL,
        store.DATASET_FALLBACK_URL,
        "https://api.zippopotam.us/us/90210",
        "https://api.zippopotam.us/gb/SW1A",
    )
    for url in allowed:
        assert store.fetch_json(url, 17) == {"ok": True}
    assert len(calls) == len(allowed)
    for call in calls:
        assert call["timeout"] == 17
        request = call["request"]
        assert request.get_method() == "GET"
        assert request.get_header("User-agent") == "EvaCountryDesk/0.1 (contact@example.invalid)"
        assert request.get_header("Accept") == "application/json"

    bad_urls = [
        "http://raw.githubusercontent.com/restcountries/restcountries/master/src/main/resources/countriesV3.1.json",
        "ftp://api.zippopotam.us/us/90210",
        "https://evil.example/countriesV3.1.json",
        "https://raw.githubusercontent.com.evil.example/restcountries/restcountries/master/src/main/resources/countriesV3.1.json",
        "https://raw.githubusercontent.com/other/repo/countriesV3.1.json",
        store.DATASET_URL + "?x=1",
        "https://cdn.jsdelivr.net/gh/other/repo@master/countriesV3.1.json",
        "https://api.zippopotam.us/US/90210",
        "https://api.zippopotam.us/us/90210/extra",
        "https://api.zippopotam.us/us/",
        "https://user:pass@api.zippopotam.us/us/90210",
        "https://api.zippopotam.us:8443/us/90210",
        "https://api.zippopotam.us/us/90210#frag",
        "https:///us/90210",
        "",
        None,
    ]
    for bad in bad_urls:
        with pytest.raises(store.CountryError) as info:
            store.fetch_json(bad)
        assert info.value.reason == "invalid_url", bad
    assert len(calls) == len(allowed)


def test_fetch_json_http_errors_and_error_messages(monkeypatch):
    store = submodule("store")
    url = "https://api.zippopotam.us/us/00000"

    def raise_http(code, body=b"", reason="Error"):
        def fake_urlopen(request, timeout=0):
            raise urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(body))

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    raise_http(404, b"{}")
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert info.value.status == 404

    raise_http(404, b'{"message": "No such postal code"}')
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "not_found"
    assert "No such postal code" in str(info.value)

    raise_http(429, b'{"error": "Too many requests"}')
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "Too many requests" in str(info.value)

    raise_http(
        503,
        b'{"success": false, "errors": [{"message": "This API version has been deprecated."}]}',
    )
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert info.value.status == 503
    assert "deprecated" in str(info.value)

    raise_http(500, b"plain upstream failure")
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "http_error"
    assert "plain upstream failure" in str(info.value)

    def raise_url_error(request, timeout=0):
        raise urllib.error.URLError("dns failure")

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"
    assert "dns failure" in str(info.value)

    def raise_timeout(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", raise_timeout)
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"


def test_fetch_json_size_cap_and_invalid_json(monkeypatch):
    store = submodule("store")
    url = "https://api.zippopotam.us/us/90210"

    def fake_urlopen(request, timeout=0):
        return _FakeUrlResponse(b'{"a": 1, "b": 2}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(store, "MAX_BODY_BYTES", 8)
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 1024)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"not json"),
    )
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"\xff\xfe"),
    )
    with pytest.raises(store.CountryError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_error_paths(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("countriesV3.1.json", COUNTRIES),
            ("api.zippopotam.us/us/90210", POSTAL_US_90210),
            ("api.zippopotam.us/ca/M5V", POSTAL_CA_M5V),
            (
                "api.zippopotam.us/us/00000",
                store.CountryError("No places found", reason="not_found", status=404),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="country-desk") as host:
        root = host.run_command("country", {})
        assert root.status == 0
        assert "Usage: eva country status" in root.text

        status_text = host.run_command("country status", {})
        assert status_text.status == 0
        assert "Country desk: keyless" in status_text.text
        assert "community data" in status_text.text
        status_json = host.run_command("country status", {"json": True})
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["coverage"]["postal_countries"] == 70
        assert payload["verified"] == "2027-01-02"

        lookup_text = host.run_command("country lookup", {"value": "CA"})
        assert lookup_text.status == 0
        assert "Canada (CA · CAN · 124)" in lookup_text.text
        assert "Capital: Ottawa" in lookup_text.text
        assert "Calling code: +1" in lookup_text.text

        lookup_name = host.run_command("country lookup", ["Canada"])
        assert lookup_name.status == 0
        assert "Canada" in lookup_name.text

        lookup_code_flag = host.run_command("country lookup", {"code": "FR", "json": True})
        assert lookup_code_flag.status == 0
        assert json.loads(lookup_code_flag.text)["name"] == "France"

        lookup_name_flag = host.run_command("country lookup", {"name": "France"})
        assert lookup_name_flag.status == 0
        assert "France (FR · FRA · 250)" in lookup_name_flag.text

        search_text = host.run_command("country search", {"query": "can"})
        assert search_text.status == 0
        assert "Canada" in search_text.text
        search_json = host.run_command(
            "country search", {"region": "Europe", "limit": 5, "json": True}
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 1
        assert payload["results"][0]["name"] == "France"

        postal_text = host.run_command(
            "country postal", {"country_code": "US", "postal_code": "90210"}
        )
        assert postal_text.status == 0
        assert "Beverly Hills" in postal_text.text
        assert "California (CA)" in postal_text.text
        assert "https://api.zippopotam.us/us/90210" in postal_text.text

        postal_json = host.run_command(
            "country postal", {"country_code": "ca", "postal_code": "m5v", "json": True}
        )
        assert postal_json.status == 0
        payload = json.loads(postal_json.text)
        assert payload["country"] == "Canada"
        assert payload["places"][0]["name"] == "Downtown Toronto"

        unknown = host.run_command("country lookup", {"code": "ZZ"})
        assert unknown.status == 1
        assert unknown.text.startswith("✗")

        both = host.run_command("country lookup", {"code": "CA", "name": "Canada"})
        assert both.status == 1
        assert both.text.startswith("✗")

        bad_code = host.run_command("country lookup", {"code": "C1"})
        assert bad_code.status == 1
        assert bad_code.text.startswith("✗")

        missing_value = host.run_command("country lookup", {})
        assert missing_value.status == 1
        assert "✗" in missing_value.text

        bad_limit = host.run_command("country search", {"limit": 0})
        assert bad_limit.status == 1
        assert bad_limit.text.startswith("✗")

        no_results = host.run_command("country search", {"query": "zzzz"})
        assert no_results.status == 0
        assert "No countries matched" in no_results.text

        bad_country = host.run_command(
            "country postal", {"country_code": "XX", "postal_code": "90210"}
        )
        assert bad_country.status == 1
        assert bad_country.text.startswith("✗")

        missing_postal = host.run_command(
            "country postal", {"country_code": "US", "postal_code": "00000"}
        )
        assert missing_postal.status == 1
        assert missing_postal.text.startswith("✗")


def test_cli_catches_unexpected_exceptions(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    cli = submodule("cli")
    services = FakeServices(profile_home=tmp_path, settings={})

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    with TestHost(module.plugin, services=services, plugin_id="country-desk") as host:
        result = host.run_command("country lookup", {"code": "CA"})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text

        postal = host.run_command(
            "country postal", {"country_code": "US", "postal_code": "90210"}
        )
        assert postal.status == 1
        assert "RuntimeError" in postal.text

    monkeypatch.setattr(
        cli,
        "status",
        lambda services: (_ for _ in ()).throw(RuntimeError("status boom")),
    )
    services2 = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services2, plugin_id="country-desk") as host:
        result = host.run_command("country status", {})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text
