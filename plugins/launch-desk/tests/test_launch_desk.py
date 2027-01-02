"""Launch Desk: manifest, status, LL2 upcoming/detail/previous and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from launch_desk_fixtures import (
    DETAIL_PAYLOAD,
    LAUNCH_ID_1,
    LAUNCH_ID_2,
    NOW,
    PREVIOUS_PAYLOAD,
    UPCOMING_PAYLOAD,
    FakeResponse,
    _cli_handler,
    _fetcher,
    _services,
)
from launch_desk_test_support import ROOT, load_package, submodule


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _store(tmp_path, routes, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.LaunchDeskStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW
    )
    return store, calls


def test_manifest_tools_cli_and_files():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "launch_detail",
        "launch_previous",
        "launch_status",
        "launch_upcoming",
    ]
    assert module.TOOLSET == "launch-desk"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: launch-desk" in text
    assert "label: Launch Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in ("ll2_base_url", "request_timeout_seconds"):
        assert f"  {key}:" in text
    assert "Launch Library 2" in text
    assert "15 requests/hour" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "launch",
        "launch detail",
        "launch previous",
        "launch status",
        "launch upcoming",
    ]
    for filename in (
        "README.md",
        "LICENSE",
        ".gitignore",
        "plugin.yaml",
        "__init__.py",
        "store.py",
        "tools.py",
        "cli.py",
    ):
        assert (ROOT / filename).is_file()
    assert (ROOT / "tests" / "conftest.py").is_file()
    assert (ROOT / "tests" / "launch_desk_test_support.py").is_file()


def test_status_default_production_base_rate_limit_and_attribution(tmp_path):
    store_mod = submodule("store")
    result = store_mod.LaunchDeskStore(_services(tmp_path)).status()

    assert result["ok"] is True
    assert result["plugin"] == "launch-desk"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "launch-desk"
    assert result["base_url"] == "https://ll.thespacedevs.com/2.3.0"
    assert result["base_source"] == "production"
    assert result["is_dev"] is False
    assert result["development_base_url"] == "https://lldev.thespacedevs.com/2.3.0"
    assert result["timeout_seconds"] == 15
    rate = result["rate_limit"]["production"]
    assert rate["anonymous_requests_per_hour"] == 15
    assert rate["window_seconds"] == 3600
    assert rate["verified"] is True
    assert rate["verified_on"] == "2027-01-02"
    assert rate["api_throttle_url"].endswith("/2.3.0/api-throttle/")
    assert result["rate_limit"]["development"]["base_url"] == (
        "https://lldev.thespacedevs.com/2.3.0"
    )
    assert result["endpoints"]["upcoming"].startswith(
        "https://ll.thespacedevs.com/2.3.0/launches/upcoming/"
    )
    assert "launches/{id}/" in result["endpoints"]["detail"]
    assert "Launch Library 2" in result["attribution"]
    assert "thespacedevs.com/llapi" in result["attribution"]
    assert result["limits"]["upcoming_limit_default"] == 10
    assert result["limits"]["upcoming_limit_max"] == 15
    assert result["limits"]["previous_limit_default"] == 10
    assert result["limits"]["previous_limit_max"] == 10
    assert result["settings"] == {"ll2_base_url": "", "request_timeout_seconds": 15}
    notes = " ".join(result["notes"])
    assert "15 requests per hour" in notes and "2027-01-02" in notes
    assert "mode=list" in notes
    assert "slip" in notes
    assert "attribution" in notes.lower()


def test_status_base_override_and_invalid_setting_fallback(tmp_path):
    store_mod = submodule("store")

    dev = store_mod.LaunchDeskStore(
        _services(tmp_path, ll2_base_url="https://lldev.thespacedevs.com/2.3.0/")
    ).status()
    assert dev["base_url"] == "https://lldev.thespacedevs.com/2.3.0"
    assert dev["base_source"] == "ll2_base_url"
    assert dev["is_dev"] is True
    assert dev["settings"]["ll2_base_url"] == "https://lldev.thespacedevs.com/2.3.0/"
    assert "development API" in " ".join(dev["notes"])

    prod_override = store_mod.LaunchDeskStore(
        _services(tmp_path, ll2_base_url="https://ll.thespacedevs.com/2.3.0")
    ).status()
    assert prod_override["base_url"] == "https://ll.thespacedevs.com/2.3.0"
    assert prod_override["base_source"] == "ll2_base_url"
    assert prod_override["is_dev"] is False

    bad_values = [
        "http://ll.thespacedevs.com/2.3.0",
        "https://evil.example/2.3.0",
        "https://ll.thespacedevs.com/",
        "https://ll.thespacedevs.com/v2",
        "https://ll.thespacedevs.com/2.3.0?x=1",
        "https://user@ll.thespacedevs.com/2.3.0",
        "https://ll.thespacedevs.com:8443/2.3.0",
        "https://ll.thespacedevs.com/2.3.0/extra",
        "not a url",
        123,
    ]
    for value in bad_values:
        result = store_mod.LaunchDeskStore(
            _services(tmp_path, ll2_base_url=value)
        ).status()
        assert result["base_url"] == "https://ll.thespacedevs.com/2.3.0", value
        assert result["base_source"] == "production", value
        assert "Invalid ll2_base_url" in result["notes"][0], value


def test_status_timeout_clamping(tmp_path):
    store_mod = submodule("store")
    for raw, expected in (
        (30, 30),
        (999, 120),
        (0, 1),
        (-5, 1),
        ("x", 15),
        (True, 15),
        (15.5, 15),
    ):
        result = store_mod.LaunchDeskStore(
            _services(tmp_path, request_timeout_seconds=raw)
        ).status()
        assert result["timeout_seconds"] == expected


def test_upcoming_normalizes_launches(tmp_path):
    store, calls = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    result = store.upcoming()

    assert len(calls) == 1
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "ll.thespacedevs.com"
    assert parsed.path == "/2.3.0/launches/upcoming/"
    assert _query(calls[0]["url"]) == {"limit": ["10"], "format": ["json"]}

    assert result["ok"] is True and result["source"] == "ll2"
    assert result["base_url"] == "https://ll.thespacedevs.com/2.3.0"
    assert result["count"] == 3
    assert result["returned_by_api"] == 5
    assert result["skipped"] == 2
    assert result["filtered_out"] == 0
    assert result["matched"] == 3
    assert result["total_upcoming"] == 495
    assert result["query"] == {"limit": 10, "provider": None, "country": None}
    assert "slip" in result["note"] and "UTC" in result["note"]

    first, second, third = result["results"]
    expected_ts = int(datetime(2027, 1, 7, 23, 59, tzinfo=UTC).timestamp())
    assert first["id"] == LAUNCH_ID_1
    assert first["name"] == "Falcon 9 Block 5 | Amazon Leo (LF-05)"
    assert first["net_utc"] == "2027-01-07T23:59:00Z"
    assert first["net_timestamp"] == expected_ts
    assert first["window_start_utc"] == "2027-01-07T23:59:00Z"
    assert first["window_end_utc"] == "2027-01-08T04:10:00Z"
    assert first["status"] == "Go for Launch" and first["status_abbrev"] == "Go"
    assert first["provider"] == "SpaceX" and first["provider_abbrev"] == "SpX"
    assert first["rocket"] == "Falcon 9 Block 5"
    assert first["pad"] == "Space Launch Complex 40"
    assert first["location"] == "Cape Canaveral SFS, FL, USA"
    assert first["country"] == "US"
    assert first["provider_country"] == "United States of America"
    assert first["mission_name"] == "Amazon Leo (LF-05)"
    assert first["mission_type"] == "Communications"
    assert first["orbit"] == "Low Earth Orbit"
    assert first["livestream_url"] is None
    assert first["webcast_live"] is False
    assert first["last_updated"] == "2026-12-31T18:03:25Z"
    assert first["url"] == (
        f"https://ll.thespacedevs.com/2.3.0/launches/{LAUNCH_ID_1}/"
    )
    assert first["slug"] == "falcon-9-block-5-amazon-leo-lf-05"
    assert first["image_url"].endswith("/falcon_9.jpg")
    short = first["mission_description_short"]
    assert short.endswith("…") and len(short) <= 241
    assert "Detailed mission background text" not in short or len(short) > 200

    assert second["id"] == LAUNCH_ID_2
    assert second["livestream_url"] == "https://www.youtube.com/watch?v=abc123"
    assert second["webcast_live"] is True
    assert second["country"] == "GF"
    assert third["id"] == "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
    assert third["mission_type"] == "Communications"
    assert third["net_timestamp"] == int(
        datetime(2027, 1, 12, 5, 30, tzinfo=UTC).timestamp()
    )

    # Custom limit is passed through.
    store2, calls2 = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    result2 = store2.upcoming(limit="2")
    assert _query(calls2[0]["url"])["limit"] == ["2"]
    assert result2["count"] == 2 and result2["matched"] == 2


def test_upcoming_provider_and_country_filters(tmp_path):
    store, calls = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    result = store.upcoming(limit=2, provider="spacex")
    assert _query(calls[0]["url"])["limit"] == ["50"]
    assert result["api_limit"] == 50
    assert result["count"] == 1
    assert result["matched"] == 1
    assert result["filtered_out"] == 2
    assert result["results"][0]["provider"] == "SpaceX"
    assert result["query"]["provider"] == "spacex"

    store2, calls2 = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    by_code = store2.upcoming(country="US")
    assert by_code["count"] == 1 and by_code["results"][0]["id"] == LAUNCH_ID_1

    store3, _ = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    by_name = store3.upcoming(country="China")
    assert by_name["count"] == 1 and by_name["results"][0]["provider_abbrev"] == "CASC"

    store4, _ = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    by_gf = store4.upcoming(country="GF")
    assert by_gf["count"] == 1 and by_gf["results"][0]["id"] == LAUNCH_ID_2

    store5, _ = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    by_location = store5.upcoming(country="Cape Canaveral")
    assert by_location["count"] == 1 and by_location["results"][0]["provider"] == "SpaceX"

    store6, _ = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    combined = store6.upcoming(provider="Ariane", country="GF")
    assert combined["count"] == 1 and combined["results"][0]["id"] == LAUNCH_ID_2

    store7, _ = _store(tmp_path, [("/launches/upcoming/", UPCOMING_PAYLOAD)])
    no_match = store7.upcoming(provider="NoSuchProvider")
    assert no_match["ok"] is True
    assert no_match["count"] == 0 and no_match["matched"] == 0
    assert no_match["filtered_out"] == 3
    assert no_match["skipped"] == 2


def test_upcoming_validation_and_tool_errors(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, calls = _store(tmp_path, [])
    for kwargs in (
        {"limit": 0},
        {"limit": 16},
        {"limit": -1},
        {"limit": "x"},
        {"limit": True},
        {"limit": 2.5},
        {"provider": "x" * 81},
        {"provider": 5},
        {"provider": "space\x00x"},
        {"country": "x" * 81},
        {"country": ["US"]},
    ):
        with pytest.raises(store_mod.LaunchDeskError) as info:
            store.upcoming(**kwargs)
        assert info.value.reason == "invalid_arguments"
    assert calls == []

    services = _services(tmp_path)
    out = tools_mod.upcoming(
        services, tools_mod.UpcomingParams.model_construct(limit=99)
    )
    assert isinstance(out, ToolError) and out.details["reason"] == "invalid_arguments"


def test_detail_normalization_and_not_found(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, calls = _store(tmp_path, [(f"/launches/{LAUNCH_ID_1}/", DETAIL_PAYLOAD)])
    result = store.detail(id=LAUNCH_ID_1)
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.path == f"/2.3.0/launches/{LAUNCH_ID_1}/"
    assert _query(calls[0]["url"]) == {"format": ["json"]}

    item = result["result"]
    assert item["id"] == LAUNCH_ID_1
    assert item["net_utc"] == "2027-01-07T23:59:00Z"
    assert item["net_precision"] == "MIN"
    assert item["status"] == "Go for Launch"
    assert item["status_description"].startswith("Current T-0 confirmed")
    assert item["provider"] == "SpaceX"
    assert item["provider_type"] == "Commercial"
    assert item["provider_country"] == "United States of America"
    assert item["provider_country_code"] == "US"
    assert item["rocket"] == "Falcon 9 Block 5"
    assert item["rocket_family"] == "Falcon 9"
    assert item["rocket_variant"] == "Block 5"
    assert item["rocket_manufacturer"] == "SpaceX"
    assert item["pad"] == "Space Launch Complex 40"
    assert item["pad_country"] == "United States of America"
    assert item["pad_country_code"] == "US"
    assert item["pad_latitude"] == 28.56194122
    assert item["pad_longitude"] == -80.57735736
    assert item["location"] == "Cape Canaveral SFS, FL, USA"
    assert item["mission_name"] == "Amazon Leo (LF-05)"
    assert item["mission_type"] == "Communications"
    assert item["mission_description"] == (
        "Amazon Leo, formerly known as Project Kuiper, is a mega constellation. "
        "This launch will carry 24 satellites to orbit."
    )
    assert item["program"] == ["Amazon Leo"]
    assert item["orbit"] == "Low Earth Orbit"
    assert item["livestream_url"] == "https://www.youtube.com/watch?v=example01"
    assert item["livestream_urls"] == [
        "https://www.youtube.com/watch?v=example01",
        "https://x.com/i/broadcasts/2ReNZvEprgWVBZ",
    ]
    assert item["info_urls"] == ["https://www.spacex.com/launches/lf-05"]
    assert item["image_url"].endswith("/falcon_9.jpg")
    assert item["infographic_url"] is None
    assert item["failreason"] is None
    assert item["probability"] is None
    assert item["weather_concerns"] is None
    assert item["launch_designator"] is None
    assert item["webcast_live"] is False
    assert item["url"] == f"https://ll.thespacedevs.com/2.3.0/launches/{LAUNCH_ID_1}/"
    assert "slip" in result["note"]

    # 404 from upstream becomes not_found in store and handler.
    def not_found(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    original = store_mod.urllib.request.urlopen
    store_mod.urllib.request.urlopen = not_found
    try:
        with pytest.raises(store_mod.LaunchDeskError) as info:
            store_mod.LaunchDeskStore(_services(tmp_path)).detail(id=LAUNCH_ID_1)
        assert info.value.reason == "not_found"
        out = tools_mod.detail(
            _services(tmp_path), tools_mod.DetailParams(id=LAUNCH_ID_1)
        )
        assert isinstance(out, ToolError) and out.details["reason"] == "not_found"
    finally:
        store_mod.urllib.request.urlopen = original


def test_detail_id_validation_and_bad_shape(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, calls = _store(tmp_path, [])
    for value in (None, "", "   ", "abc/def", "abc?x=1", "..", "a" * 65, "id with space", True, 1.5):
        with pytest.raises(store_mod.LaunchDeskError) as info:
            store.detail(id=value)
        assert info.value.reason == "invalid_arguments", value
    assert calls == []

    out = tools_mod.detail(
        _services(tmp_path), tools_mod.DetailParams.model_construct(id="bad/id")
    )
    assert isinstance(out, ToolError) and out.details["reason"] == "invalid_arguments"

    # Numeric ids are accepted for older LL2 records.
    store_num, calls_num = _store(
        tmp_path, [("/launches/12345/", {"id": 12345, "name": "Legacy Launch", "net": "2020-01-01T00:00:00Z"})]
    )
    numeric = store_num.detail(id=12345)
    assert numeric["result"]["id"] == "12345"
    assert "/launches/12345/" in calls_num[0]["url"]

    bad, _ = _store(tmp_path, [(f"/launches/{LAUNCH_ID_1}/", {"unexpected": True})])
    with pytest.raises(store_mod.LaunchDeskError) as info:
        bad.detail(id=LAUNCH_ID_1)
    assert info.value.reason == "bad_upstream_response"


def test_previous_normalization_limit_and_validation(tmp_path):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    store, calls = _store(tmp_path, [("/launches/previous/", PREVIOUS_PAYLOAD)])
    result = store.previous(limit=5)
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.path == "/2.3.0/launches/previous/"
    assert _query(calls[0]["url"]) == {"limit": ["5"], "format": ["json"]}
    assert result["ok"] is True
    assert result["query"] == {"limit": 5}
    assert result["count"] == 2
    assert result["returned_by_api"] == 3
    assert result["skipped"] == 1
    assert result["total_previous"] == 7722
    first, second = result["results"]
    assert first["name"] == "Vega-C | IRIDE 1"
    assert first["net_utc"] == "2026-12-28T09:44:25Z"
    assert first["status"] == "Launch Successful"
    assert first["provider"] == "Avio S.p.A"
    assert first["rocket"] == "Vega-C"
    assert first["pad"] == "Ariane Launch Area 1 (ELV)"
    assert first["location"] == "Guiana Space Centre, French Guiana"
    assert first["mission_type"] == "Earth Science"
    assert second["provider"] == "Rocket Lab" and second["country"] == "NZ"
    assert "most recent first" in result["note"]

    for bad in (0, 11, "x", True, -2):
        with pytest.raises(store_mod.LaunchDeskError) as info:
            store.previous(limit=bad)
        assert info.value.reason == "invalid_arguments"
    out = tools_mod.previous(
        _services(tmp_path), tools_mod.PreviousParams.model_construct(limit=99)
    )
    assert isinstance(out, ToolError) and out.details["reason"] == "invalid_arguments"


def test_http_transport_errors_rate_limit_timeout_and_guards(tmp_path, monkeypatch):
    store_mod = submodule("store")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append({"url": request.full_url, "timeout": timeout, "headers": dict(request.headers)})
        return FakeResponse(UPCOMING_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.LaunchDeskStore(
        _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
    )
    result = store.upcoming(limit=3)
    assert result["count"] == 3
    assert seen[0]["timeout"] == 9.0
    headers = {k.lower(): v for k, v in seen[0]["headers"].items()}
    assert "EvaLaunchDesk" in headers["user-agent"]

    # 429 -> rate_limited with an actionable message (and ToolError via handler).
    def throttle(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", throttle)
    tools_mod = submodule("tools")
    out = tools_mod.upcoming(_services(tmp_path), tools_mod.UpcomingParams())
    assert isinstance(out, ToolError)
    assert out.details["reason"] == "rate_limited"
    assert out.details["status"] == 429
    assert "15 requests per hour" in out.message
    assert "lldev.thespacedevs.com" in out.message

    # 500 -> http.
    def server_error(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "Unavailable", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", server_error)
    with pytest.raises(store_mod.LaunchDeskError) as info:
        store.upcoming()
    assert (info.value.reason, info.value.status) == ("http", 503)

    # Network error.
    def network_down(request, timeout=None):
        raise urllib.error.URLError("dns")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", network_down)
    with pytest.raises(store_mod.LaunchDeskError) as info:
        store.previous()
    assert info.value.reason == "network"

    # Invalid JSON.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"<html>nope</html>"),
    )
    with pytest.raises(store_mod.LaunchDeskError) as info:
        store.detail(id=LAUNCH_ID_1)
    assert info.value.reason == "bad_upstream_response"

    # Oversized body.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store_mod.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store_mod.LaunchDeskError) as info:
        store.upcoming()
    assert info.value.reason == "too_large"

    # URL guards: only https on allowed hosts, under the configured base.
    for url, base in (
        ("https://evil.example/launches/upcoming/", "https://ll.thespacedevs.com/2.3.0"),
        ("http://ll.thespacedevs.com/2.3.0/launches/upcoming/", "https://ll.thespacedevs.com/2.3.0"),
        ("https://ll.thespacedevs.com/2.2.0/launches/upcoming/", "https://ll.thespacedevs.com/2.3.0"),
        ("https://ll.thespacedevs.com/2.3.0/other/", "https://ll.thespacedevs.com/2.3.0"),
    ):
        with pytest.raises(store_mod.LaunchDeskError) as info:
            store._fetch_json("test", url, base=base)
        assert info.value.reason == "invalid_arguments"

    # Injected fetcher failures are wrapped as network errors.
    def boom(url, headers):
        raise RuntimeError("boom")

    bad = store_mod.LaunchDeskStore(_services(tmp_path), fetcher=boom)
    with pytest.raises(store_mod.LaunchDeskError) as info:
        bad.upcoming()
    assert info.value.reason == "network"

    # Dev base override changes the URL used.
    dev_store, dev_calls = _store(
        tmp_path,
        [("/launches/upcoming/", UPCOMING_PAYLOAD)],
        ll2_base_url="https://lldev.thespacedevs.com/2.3.0",
    )
    dev_result = dev_store.upcoming(limit=1)
    assert dev_calls[0]["url"].startswith("https://lldev.thespacedevs.com/2.3.0/launches/upcoming/")
    assert dev_result["is_dev"] is True
    assert "development API" in " ".join(dev_result["notes"])


def test_cli_registration_help_and_error_paths(tmp_path):
    module = load_package()
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="launch-desk", services=services)

    root = _cli_handler(module, "launch")(ctx, {})
    assert root.status == 0
    for command in (
        "eva launch status",
        "eva launch upcoming",
        "eva launch detail",
        "eva launch previous",
    ):
        assert command in root.text
    assert "Launch Library 2" in root.text

    status = _cli_handler(module, "launch status")(ctx, {})
    assert status.status == 0
    assert "Launch Desk" in status.text
    assert "ll.thespacedevs.com/2.3.0" in status.text
    assert "15 requests/hour" in status.text
    status_json = json.loads(
        _cli_handler(module, "launch status")(ctx, {"json": True}).text
    )
    assert status_json["base_url"] == "https://ll.thespacedevs.com/2.3.0"

    # Validation errors happen before any network request.
    upcoming_cmd = _cli_handler(module, "launch upcoming")
    bad_limit = upcoming_cmd(ctx, {"limit": 99})
    assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
    assert "limit" in bad_limit.text

    detail_cmd = _cli_handler(module, "launch detail")
    missing = detail_cmd(ctx, {})
    assert missing.status == 1 and missing.text.startswith("✗")
    assert "id is required" in missing.text
    bad_id = detail_cmd(ctx, {"id": "bad/id"})
    assert bad_id.status == 1 and bad_id.text.startswith("✗")
    assert "id" in bad_id.text

    previous_cmd = _cli_handler(module, "launch previous")
    bad_prev = previous_cmd(ctx, {"limit": 0})
    assert bad_prev.status == 1 and bad_prev.text.startswith("✗")
    assert "limit" in bad_prev.text


def test_testhost_tools_and_cli_end_to_end(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        if "/launches/upcoming/" in url:
            return FakeResponse(UPCOMING_PAYLOAD)
        if f"/launches/{LAUNCH_ID_1}/" in url:
            return FakeResponse(DETAIL_PAYLOAD)
        if "/launches/previous/" in url:
            return FakeResponse(PREVIOUS_PAYLOAD)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    fake_services = FakeServices(
        profile_home=tmp_path, settings={"request_timeout_seconds": 9}
    )
    with TestHost(module.plugin, services=fake_services, plugin_id="launch-desk") as host:
        status = host.call_tool("launch_status", {})
        assert status["plugin"] == "launch-desk"
        assert status["timeout_seconds"] == 9
        assert status["base_url"] == "https://ll.thespacedevs.com/2.3.0"

        upcoming = host.call_tool("launch_upcoming", {"limit": 2, "provider": "SpaceX"})
        assert upcoming["count"] == 1
        assert upcoming["results"][0]["provider"] == "SpaceX"

        detail = host.call_tool("launch_detail", {"id": LAUNCH_ID_1})
        assert detail["result"]["rocket"] == "Falcon 9 Block 5"
        assert detail["result"]["net_precision"] == "MIN"

        previous = host.call_tool("launch_previous", {"limit": 2})
        assert previous["count"] == 2
        assert previous["results"][0]["name"] == "Vega-C | IRIDE 1"

        # ToolParams schema rejections.
        for tool_name, payload in (
            ("launch_upcoming", {"limit": 16}),
            ("launch_upcoming", {"limit": 0}),
            ("launch_previous", {"limit": 11}),
            ("launch_detail", {"id": ""}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, payload)

        # Handler-level validation returns ToolError, never raises.
        bad_id = host.call_tool("launch_detail", {"id": "bad/id"})
        assert isinstance(bad_id, ToolError)
        assert bad_id.details["reason"] == "invalid_arguments"

        # CLI surfaces.
        root = host.run_command("launch", {})
        assert root.status == 0 and "Usage: eva launch" in root.text

        status_json = host.run_command("launch status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["timeout_seconds"] == 9

        upcoming_json = host.run_command(
            "launch upcoming", {"limit": 3, "json": True}
        )
        assert upcoming_json.status == 0
        payload = json.loads(upcoming_json.text)
        assert payload["count"] == 3 and payload["total_upcoming"] == 495

        upcoming_text = host.run_command(
            "launch upcoming", {"limit": 2, "provider": "SpaceX"}
        )
        assert upcoming_text.status == 0
        assert "Falcon 9 Block 5 | Amazon Leo (LF-05)" in upcoming_text.text
        assert "2027-01-07T23:59:00Z" in upcoming_text.text

        detail_text = host.run_command("launch detail", {"id": LAUNCH_ID_1})
        assert detail_text.status == 0
        assert "Falcon 9 Block 5" in detail_text.text
        assert "NET: 2027-01-07T23:59:00Z" in detail_text.text

        detail_json = host.run_command(
            "launch detail", {"id": LAUNCH_ID_1, "json": True}
        )
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["result"]["id"] == LAUNCH_ID_1

        previous_text = host.run_command("launch previous", {"limit": 2})
        assert previous_text.status == 0
        assert "Vega-C | IRIDE 1" in previous_text.text
        previous_json = host.run_command("launch previous", {"limit": 1, "json": True})
        assert previous_json.status == 0
        assert json.loads(previous_json.text)["count"] == 1

        # CLI errors exit 1 with a leading ✗.
        bad_limit = host.run_command("launch upcoming", {"limit": 99})
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        assert "limit" in bad_limit.text
        bad_detail = host.run_command("launch detail", {"id": "bad/id"})
        assert bad_detail.status == 1 and bad_detail.text.startswith("✗")
