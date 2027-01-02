"""Radio Dial tests: Radio Browser search, top, station, transport and CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from radio_dial_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 5, 45, tzinfo=UTC).timestamp()
UUID_JAZZ = "d28420a4-eccf-47a2-ace1-088c7e7cb7e0"
UUID_SMOOTH = "ef07dbb2-1176-4b09-bb87-9e841300c3cf"

STATION_JAZZ = {
    "stationuuid": UUID_JAZZ,
    "name": "101 SMOOTH JAZZ",
    "url": "http://jking.cdnstream1.com/b22139_128mp3",
    "url_resolved": "http://jking.cdnstream1.com/b22139_128mp3",
    "homepage": "https://www.101smoothjazz.com/",
    "favicon": "https://www.101smoothjazz.com/favicon.ico",
    "country": "The United States Of America",
    "countrycode": "US",
    "language": "english",
    "tags": "easy listening,jazz,smooth jazz",
    "codec": "MP3",
    "bitrate": 192,
    "votes": 1014,
    "clickcount": 3892,
}

STATION_SMOOTH = {
    "stationuuid": UUID_SMOOTH,
    "name": "Smooth Jazz Lounge",
    "url": "https://radio4.vip-radios.fm:18060/stream-128kmp3-SmoothJazzLounge",
    "url_resolved": "https://radio4.vip-radios.fm:18060/stream-128kmp3-SmoothJazzLounge",
    "homepage": "",
    "favicon": "",
    "country": "Brazil",
    "countrycode": "BR",
    "language": "english",
    "tags": "jazz,smooth jazz,smooth lounge",
    "codec": "MP3",
    "bitrate": 128,
    "votes": 113,
    "clickcount": 1180,
}

STATION_CA = {
    "stationuuid": "a2b92b15-ce28-4007-a756-b431abeb1059",
    "name": "A MISSISSIPPI BLUES",
    "url_resolved": "https://cast1.torontocast.com:4450/;?type=http&nocache=1745625391",
    "url": "https://cast1.torontocast.com:4450/",
    "homepage": "https://example.ca/",
    "favicon": "https://example.ca/favicon.ico",
    "country": "Canada",
    "countrycode": "CA",
    "language": "english",
    "tags": "blues,blues rock,country,delta blues,guitar,guitarist,jazz,rock,soft blues",
    "codec": "MP3",
    "bitrate": 320,
    "votes": 92,
    "clickcount": 254,
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, dict(headers)))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, BaseException):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(routes, tmp_path, clock=NOW, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.RadioDialStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: clock
    )
    return store, calls


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["radio_search", "radio_station", "radio_status", "radio_top"]
    for tool in module.plugin.tools:
        assert tool.toolset == "radio-dial"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for snippet in (
        "name: radio-dial",
        "label: Radio Dial",
        "kind: standalone",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "manifest_version: 2",
        'requires_hermes: ">=1.1.0"',
        "provides_hooks: []",
        "provides_middleware: []",
        "  base_url:",
        "  request_timeout_seconds:",
    ):
        assert snippet in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["radio", "radio search", "radio station", "radio status", "radio top"]


def test_status_reports_base_mirrors_timeout_and_limits(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(
        store_mod,
        "fetch_json",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")),
    )
    result = store_mod.status(_services(tmp_path, request_timeout_seconds=45))
    assert result["ok"] is True
    assert result["plugin"] == "radio-dial"
    assert result["version"] == "0.1.0"
    assert result["key_required"] is False
    assert result["base_url"] == "https://all.api.radio-browser.info"
    assert result["default_base_url"] == "https://all.api.radio-browser.info"
    assert "https://de1.api.radio-browser.info" in result["mirrors"]
    assert "https://all.api.radio-browser.info" in result["mirrors"]
    assert "mirror" in result["mirrors_note"].lower()
    assert result["sources"]["search"].endswith("/json/stations/search")
    assert result["request_timeout_seconds"] == 45
    assert result["timeouts"]["request_timeout_seconds"] == 45
    assert result["limits"]["max_limit"] == 50
    assert "never proxies" in result["note"].lower() or "never prox" in result["note"].lower()
    assert "User-Agent" in result["user_agent"] or "EvaRadioDial" in result["user_agent"]

    high = store_mod.status(_services(tmp_path, request_timeout_seconds=999))
    assert high["request_timeout_seconds"] == 120
    low = store_mod.status(_services(tmp_path, request_timeout_seconds=0))
    assert low["request_timeout_seconds"] == 1

    custom = store_mod.status(
        _services(tmp_path, base_url="https://de1.api.radio-browser.info/")
    )
    assert custom["base_url"] == "https://de1.api.radio-browser.info"
    assert custom["sources"]["search"] == "https://de1.api.radio-browser.info/json/stations/search"


def test_status_invalid_base_url_returns_tool_error(tmp_path):
    store_mod = submodule("store")
    tools = submodule("tools")
    for bad in (
        "http://all.api.radio-browser.info",
        "https://user:pass@all.api.radio-browser.info",
        "https://all.api.radio-browser.info?x=1",
        "https://all.api.radio-browser.info#frag",
        "not a url",
    ):
        services = _services(tmp_path, base_url=bad)
        with pytest.raises(store_mod.RadioError) as excinfo:
            store_mod.status(services)
        assert excinfo.value.reason == "invalid_base_url", bad
        result = tools.status(services)
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "invalid_base_url"


def test_search_normalizes_filters_and_limit(tmp_path):
    rows = [STATION_JAZZ, STATION_SMOOTH, STATION_CA, "not-a-dict", {"name": "no uuid"}]
    store, calls = _store({"stations/search": rows}, tmp_path)
    result = store.search(
        query="jazz", country="us", tag="smooth jazz", language="english", limit=2
    )
    assert result["ok"] is True
    assert result["base_url"] == "https://all.api.radio-browser.info"
    assert result["query"] == "jazz" and result["name"] == "jazz"
    assert result["country"] == "US" and result["countrycode"] == "US"
    assert result["tag"] == "smooth jazz" and result["language"] == "english"
    assert result["limit"] == 2
    assert result["total"] == 5 and result["skipped"] == 2
    assert result["matched"] == 3 and result["count"] == 2
    assert result["stations"] is result["items"]
    assert result["fetched_at"] == "2027-01-02T05:45:00Z"

    first = result["stations"][0]
    assert first == {
        "uuid": UUID_JAZZ,
        "name": "101 SMOOTH JAZZ",
        "country": "The United States Of America",
        "countrycode": "US",
        "language": "english",
        "tags": "easy listening,jazz,smooth jazz",
        "codec": "MP3",
        "bitrate": 192,
        "homepage": "https://www.101smoothjazz.com/",
        "favicon": "https://www.101smoothjazz.com/favicon.ico",
        "stream_url": "http://jking.cdnstream1.com/b22139_128mp3",
        "votes": 1014,
        "clickcount": 3892,
    }
    second = result["stations"][1]
    assert second["uuid"] == UUID_SMOOTH
    assert second["homepage"] is None and second["favicon"] is None
    assert second["stream_url"].startswith("https://")

    url, headers = calls[0]
    assert url.startswith("https://all.api.radio-browser.info/json/stations/search?")
    assert _query(url) == {
        "name": ["jazz"],
        "countrycode": ["US"],
        "tag": ["smooth jazz"],
        "language": ["english"],
        "limit": ["2"],
        "hidebroken": ["true"],
        "order": ["clickcount"],
        "reverse": ["true"],
    }
    assert headers["User-Agent"].startswith("EvaRadioDial/0.1")
    assert headers["Accept"] == "application/json"
    assert "never fetched" in result["note"]

    # Omitted filters are not sent; all filters are optional.
    broad = store.search(limit=1)
    assert broad["query"] is None and broad["country"] is None
    assert broad["tag"] is None and broad["language"] is None
    broad_query = _query(calls[-1][0])
    assert "name" not in broad_query and "countrycode" not in broad_query
    assert "tag" not in broad_query and "language" not in broad_query
    assert broad_query["limit"] == ["1"]

    custom_store, custom_calls = _store(
        {"stations/search": [STATION_CA]},
        tmp_path,
        base_url="https://de1.api.radio-browser.info/",
    )
    custom = custom_store.search(tag="jazz")
    assert custom["base_url"] == "https://de1.api.radio-browser.info"
    assert custom_calls[0][0].startswith(
        "https://de1.api.radio-browser.info/json/stations/search?"
    )


def test_search_url_safety_and_malformed_fields(tmp_path):
    evil = {
        "stationuuid": UUID_JAZZ,
        "name": "Evil Stream",
        "url_resolved": "javascript:alert(1)",
        "url": "https://fallback.example/stream",
        "homepage": "ftp://example.com/",
        "favicon": "javascript:alert(2)",
        "country": "Nowhere",
        "countrycode": "us",
        "language": "",
        "tags": "",
        "codec": "MP3",
        "bitrate": "128",
        "votes": "12",
        "clickcount": "bad",
    }
    store, _ = _store({"stations/search": [evil]}, tmp_path)
    result = store.search()
    station = result["stations"][0]
    assert station["uuid"] == UUID_JAZZ
    assert station["stream_url"] is None  # unsafe url_resolved is never replaced by url
    assert station["homepage"] is None and station["favicon"] is None
    assert station["countrycode"] == "US"
    assert station["bitrate"] == 128 and station["votes"] == 12 and station["clickcount"] == 0

    # If url_resolved is absent/blank, a valid http(s) url may be used.
    fallback = {
        "stationuuid": UUID_SMOOTH,
        "name": "Fallback",
        "url_resolved": "",
        "url": "https://fallback.example/stream",
    }
    store, _ = _store({"stations/search": [fallback]}, tmp_path)
    station = store.search()["stations"][0]
    assert station["stream_url"] == "https://fallback.example/stream"

    for bad_url in ("ftp://example.com/stream", "javascript:alert(1)", "//host/stream", "not a url"):
        raw = dict(STATION_JAZZ)
        raw["url_resolved"] = bad_url
        store, _ = _store({"stations/search": [raw]}, tmp_path)
        assert store.search()["stations"][0]["stream_url"] is None, bad_url


def test_search_validation_errors(tmp_path):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    calls = []
    store = store_mod.RadioDialStore(
        services, fetcher=lambda url, headers: calls.append(url) or []
    )
    for kwargs, reason in [
        ({"country": "UK"}, "invalid_country"),
        ({"country": "USA"}, "invalid_country"),
        ({"country": 1}, "invalid_country"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 51}, "invalid_limit"),
        ({"limit": True}, "invalid_limit"),
        ({"limit": 1.5}, "invalid_limit"),
        ({"query": 3}, "invalid_arguments"),
        ({"tag": 3}, "invalid_arguments"),
        ({"language": 3}, "invalid_arguments"),
    ]:
        with pytest.raises(store_mod.RadioError) as excinfo:
            store.search(**kwargs)
        assert excinfo.value.reason == reason, kwargs
    assert calls == []
    result = tools.search(services, tools.RadioSearchParams(country="USA"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_country"


def test_top_without_country_uses_topclick_and_sorts(tmp_path):
    unsorted = [
        {**STATION_SMOOTH, "clickcount": 50, "votes": 10},
        {**STATION_JAZZ, "clickcount": 500, "votes": 2},
        {**STATION_CA, "clickcount": 500, "votes": 20},
    ]
    store, calls = _store({"stations/topclick": unsorted}, tmp_path)
    result = store.top()
    assert result["ok"] is True
    assert result["country"] is None and result["countrycode"] is None
    assert result["limit"] == 20
    assert result["count"] == 3 and result["order"] == "clickcount"
    assert [item["uuid"] for item in result["stations"]] == [
        "a2b92b15-ce28-4007-a756-b431abeb1059",
        UUID_JAZZ,
        UUID_SMOOTH,
    ]
    assert result["stations"] is result["items"]
    url, headers = calls[0]
    assert url == "https://all.api.radio-browser.info/json/stations/topclick/20"
    assert headers["User-Agent"].startswith("EvaRadioDial/0.1")

    limited, calls2 = _store({"stations/topclick": unsorted}, tmp_path)
    top5 = limited.top(limit=5)
    assert top5["count"] == 3
    assert calls2[0][0].endswith("/json/stations/topclick/5")


def test_top_with_country_uses_search_endpoint_and_validates(tmp_path):
    rows = [STATION_CA, {**STATION_CA, "stationuuid": "34a15ee8-a71b-4004-8fce-83650b46af66", "name": "Acid Jazz", "clickcount": 134}]
    store, calls = _store({"stations/search": rows}, tmp_path)
    result = store.top(country="ca", limit=1)
    assert result["ok"] is True
    assert result["country"] == "CA" and result["countrycode"] == "CA"
    assert result["count"] == 1 and result["matched"] == 2
    assert result["stations"][0]["name"] == "A MISSISSIPPI BLUES"
    url, _ = calls[0]
    assert url.startswith("https://all.api.radio-browser.info/json/stations/search?")
    assert _query(url) == {
        "countrycode": ["CA"],
        "limit": ["1"],
        "hidebroken": ["true"],
        "order": ["clickcount"],
        "reverse": ["true"],
    }
    assert "topclick endpoint ignores countrycode" in result["note"]

    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for kwargs, reason in [
        ({"country": "UK"}, "invalid_country"),
        ({"country": "CAN"}, "invalid_country"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 51}, "invalid_limit"),
    ]:
        with pytest.raises(store_mod.RadioError) as excinfo:
            store.top(**kwargs)
        assert excinfo.value.reason == reason, kwargs
    result = tools.top(services, tools.RadioTopParams(limit=100))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_limit"


def test_station_by_uuid_normalization_and_errors(tmp_path):
    store, calls = _store({"stations/byuuid": [STATION_JAZZ]}, tmp_path)
    result = store.station(UUID_JAZZ.upper())
    assert result["ok"] is True
    assert result["uuid"] == UUID_JAZZ
    assert result["station"]["uuid"] == UUID_JAZZ
    assert result["station"]["stream_url"] == "http://jking.cdnstream1.com/b22139_128mp3"
    assert result["stream_url"] == result["station"]["stream_url"]
    url, headers = calls[0]
    assert url == f"https://all.api.radio-browser.info/json/stations/byuuid/{UUID_JAZZ}"
    assert headers["User-Agent"].startswith("EvaRadioDial/0.1")
    assert "never fetched" in result["note"] or "not fetched" in result["note"]

    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for bad_uuid in ("", "not-a-uuid", "123", UUID_JAZZ + "x", None, 5):
        with pytest.raises(store_mod.RadioError) as excinfo:
            store.station(bad_uuid)  # type: ignore[arg-type]
        assert excinfo.value.reason == "invalid_uuid", bad_uuid
    result = tools.station(services, tools.RadioStationParams(uuid="bad"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_uuid"

    missing, calls2 = _store({"stations/byuuid": []}, tmp_path)
    with pytest.raises(store_mod.RadioError) as excinfo:
        missing.station(UUID_JAZZ)
    assert excinfo.value.reason == "not_found"
    assert len(calls2) == 1

    bad, _ = _store({"stations/byuuid": {"not": "list"}}, tmp_path)
    with pytest.raises(store_mod.RadioError) as excinfo:
        bad.station(UUID_JAZZ)
    assert excinfo.value.reason == "bad_upstream_response"

    invalid_stream = dict(STATION_JAZZ)
    invalid_stream["url_resolved"] = "javascript:alert(1)"
    unsafe_store, _ = _store({"stations/byuuid": [invalid_stream]}, tmp_path)
    unsafe = unsafe_store.station(UUID_JAZZ)
    assert unsafe["stream_url"] is None and unsafe["station"]["stream_url"] is None


def test_urlopen_transport_headers_timeout_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=27)
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["timeout"] = timeout
        return _FakeResponse([STATION_JAZZ])

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = store_mod.RadioDialStore(services, clock=lambda: NOW).search(query="jazz")
    assert result["ok"] is True and result["count"] == 1
    assert captured["url"].startswith("https://all.api.radio-browser.info/json/stations/search?")
    assert captured["timeout"] == 27
    headers = {k.lower(): v for k, v in captured["headers"].items()}
    assert headers["user-agent"].startswith("EvaRadioDial/0.1")
    assert headers["accept"] == "application/json"

    def rate_limited(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, io.BytesIO(b'{"message":"slow down"}')
        )

    monkeypatch.setattr(urllib.request, "urlopen", rate_limited)
    tools = submodule("tools")
    error = tools.search(services, tools.RadioSearchParams(query="jazz"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "rate_limited"
    assert error.details["status"] == 429

    def not_found_http(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", {}, io.BytesIO(b"missing")
        )

    monkeypatch.setattr(urllib.request, "urlopen", not_found_http)
    error = tools.station(services, tools.RadioStationParams(uuid=UUID_JAZZ))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "not_found"

    def invalid_json(request, timeout=None):
        return _FakeResponse(b"not json")

    monkeypatch.setattr(urllib.request, "urlopen", invalid_json)
    error = tools.search(services, tools.RadioSearchParams(query="jazz"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    def oversized(request, timeout=None):
        return _FakeResponse(b"[" + b" " * (store_mod.MAX_BODY_BYTES + 1) + b"]")

    monkeypatch.setattr(urllib.request, "urlopen", oversized)
    error = tools.search(services, tools.RadioSearchParams(query="jazz"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "response_too_large"

    with pytest.raises(store_mod.RadioError) as excinfo:
        store_mod.fetch_json("http://all.api.radio-browser.info/json/stats")
    assert excinfo.value.reason == "invalid_url"


def test_bad_payload_returns_tool_error(tmp_path):
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    store = store_mod.RadioDialStore(services, fetcher=lambda *a: {"not": "a list"})
    original = tools._store
    tools._store = lambda services: store
    try:
        for handler, params in [
            (tools.search, tools.RadioSearchParams(query="jazz")),
            (tools.top, tools.RadioTopParams()),
            (tools.station, tools.RadioStationParams(uuid=UUID_JAZZ)),
        ]:
            result = handler(services, params)
            assert isinstance(result, ToolError)
            assert result.details["reason"] == "bad_upstream_response"
    finally:
        tools._store = original


def test_tools_through_testhost_and_cli(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    calls = []

    def fake_fetch(url, headers, *, timeout=15):
        calls.append((url, dict(headers), timeout))
        if "byuuid" in url:
            return [STATION_JAZZ]
        if "topclick" in url:
            return [STATION_JAZZ, STATION_SMOOTH]
        if "stations/search" in url:
            q = _query(url)
            if q.get("countrycode") == ["CA"]:
                return [STATION_CA]
            if q.get("name") == ["jazz"]:
                return [STATION_JAZZ, STATION_SMOOTH]
            return [STATION_CA]
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod, "fetch_json", fake_fetch)
    fake_services = FakeServices(profile_home=tmp_path, settings={"request_timeout_seconds": 20})
    with TestHost(module.plugin, services=fake_services, plugin_id="radio-dial") as host:
        status = host.call_tool("radio_status", {})
        assert status["plugin"] == "radio-dial"
        search = host.call_tool(
            "radio_search",
            {"query": "jazz", "country": "US", "tag": "jazz", "language": "english", "limit": 5},
        )
        assert search["count"] == 2
        top = host.call_tool("radio_top", {"limit": 1})
        assert top["count"] == 1 and top["stations"][0]["uuid"] == UUID_JAZZ
        station = host.call_tool("radio_station", {"uuid": UUID_JAZZ})
        assert station["stream_url"].endswith("128mp3")

        with pytest.raises(ArgumentError):
            host.call_tool("radio_search", {"limit": "many"})

        root = host.run_command("radio", {})
        assert root.status == 0 and "Usage: eva radio" in root.text and "eva radio top" in root.text

        status_json = host.run_command("radio status", {"json": True})
        assert status_json.status == 0
        status_payload = json.loads(status_json.text)
        assert status_payload["plugin"] == "radio-dial"
        assert status_payload["request_timeout_seconds"] == 20
        status_text = host.run_command("radio status", {})
        assert status_text.status == 0 and "Radio Browser" in status_text.text

        search_json = host.run_command(
            "radio search",
            {"query": "jazz", "limit": 5, "json": True},
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 2 and payload["stations"][0]["name"] == "101 SMOOTH JAZZ"
        search_text = host.run_command("radio search", {"query": "jazz"})
        assert search_text.status == 0 and "101 SMOOTH JAZZ" in search_text.text
        filtered_text = host.run_command(
            "radio search", {"country": "CA", "tag": "jazz"}
        )
        assert filtered_text.status == 0 and "A MISSISSIPPI BLUES" in filtered_text.text

        top_json = host.run_command("radio top", {"country": "CA", "limit": 1, "json": True})
        assert top_json.status == 0
        assert json.loads(top_json.text)["stations"][0]["countrycode"] == "CA"
        top_text = host.run_command("radio top", {"limit": 2})
        assert top_text.status == 0 and "101 SMOOTH JAZZ" in top_text.text

        station_json = host.run_command("radio station", {"uuid": UUID_JAZZ, "json": True})
        assert station_json.status == 0
        assert json.loads(station_json.text)["stream_url"].endswith("128mp3")
        station_text = host.run_command("radio station", {"uuid": UUID_JAZZ})
        assert station_text.status == 0 and "101 SMOOTH JAZZ" in station_text.text
        assert "http://jking" in station_text.text

        failed_uuid = host.run_command("radio station", {"uuid": "bad"})
        assert failed_uuid.status == 1 and failed_uuid.text.startswith("✗")
        failed_limit = host.run_command("radio top", {"limit": 99})
        assert failed_limit.status == 1 and failed_limit.text.startswith("✗")
        failed_country = host.run_command("radio search", {"country": "USA"})
        assert failed_country.status == 1 and failed_country.text.startswith("✗")
        assert all(call[2] == 20 for call in calls)
