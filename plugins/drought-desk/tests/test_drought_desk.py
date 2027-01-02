"""Drought Desk: USDM state/history/county stats, CLI and offline transport."""
from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime, timedelta

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from drought_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC).timestamp()


def _state_row(date, abbr, none, d0, d1, d2, d3, d4, valid_end):
    return {
        "mapDate": f"{date}T00:00:00",
        "stateAbbreviation": abbr,
        "none": none,
        "d0": d0,
        "d1": d1,
        "d2": d2,
        "d3": d3,
        "d4": d4,
        "validStart": f"{date}T00:00:00",
        "validEnd": f"{valid_end}T23:59:59",
        "statisticFormatID": 1,
    }


STATE_CA_STATS = [
    _state_row("2026-12-29", "CA", 88.15, 11.85, 2.92, 0.0, 0.0, 0.0, "2027-01-04"),
    _state_row("2026-12-22", "CA", 80.53, 19.47, 3.68, 0.0, 0.0, 0.0, "2026-12-28"),
    _state_row("2026-12-15", "CA", 80.35, 19.65, 3.82, 0.0, 0.0, 0.0, "2026-12-21"),
    _state_row("2026-12-08", "CA", 80.35, 19.65, 3.82, 0.0, 0.0, 0.0, "2026-12-14"),
    _state_row("2026-12-01", "CA", 77.14, 22.86, 3.82, 0.0, 0.0, 0.0, "2026-12-07"),
]
STATE_CA_DSCI = [
    {"name": "California", "mapDate": "2026-12-15T00:00:00", "dsci": 25},
    {"name": "California", "mapDate": "2026-12-22T00:00:00", "dsci": 23},
    {"name": "California", "mapDate": "2026-12-29T00:00:00", "dsci": 15},
]
STATE_PR_STATS = [
    _state_row("2026-12-29", "PR", 33.13, 66.87, 29.17, 7.21, 0.0, 0.0, "2027-01-04"),
]
STATE_PR_DSCI = [
    {"name": "Puerto Rico", "mapDate": "2026-12-29T00:00:00", "dsci": 125},
]


def _county_row(date, fips, county, state, none, d0, d1, d2, d3, d4, valid_end):
    return {
        "mapDate": f"{date}T00:00:00",
        "fips": fips,
        "county": county,
        "state": state,
        "none": none,
        "d0": d0,
        "d1": d1,
        "d2": d2,
        "d3": d3,
        "d4": d4,
        "validStart": f"{date}T00:00:00",
        "validEnd": f"{valid_end}T23:59:59",
        "statisticFormatID": 1,
    }


COUNTY_CA_STATS = [
    _county_row("2026-12-29", "06037", "Los Angeles County", "CA", 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, "2027-01-04"),
    _county_row("2026-12-29", "06067", "Sacramento County", "CA", 90.0, 10.0, 4.0, 0.0, 0.0, 0.0, "2027-01-04"),
    _county_row("2026-12-29", "06001", "Alameda County", "CA", 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, "2027-01-04"),
    _county_row("2026-12-22", "06037", "Los Angeles County", "CA", 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, "2026-12-28"),
    _county_row("2026-12-22", "06067", "Sacramento County", "CA", 85.0, 15.0, 6.0, 1.0, 0.0, 0.0, "2026-12-28"),
    _county_row("2026-12-22", "06001", "Alameda County", "CA", 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, "2026-12-28"),
    {"mapDate": "not-a-date", "fips": "06067"},
    "junk",
]
COUNTY_CA_DSCI = [
    {"state": "CA", "county": "Los Angeles County", "fips": "06037", "mapDate": "2026-12-29T00:00:00", "dsci": 0},
    {"state": "CA", "county": "Sacramento County", "fips": "06067", "mapDate": "2026-12-29T00:00:00", "dsci": 14},
    {"state": "CA", "county": "Alameda County", "fips": "06001", "mapDate": "2026-12-29T00:00:00", "dsci": 0},
    {"state": "CA", "county": "Sacramento County", "fips": "06067", "mapDate": "2026-12-22T00:00:00", "dsci": 22},
]


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return value(url, headers)
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _routes_state():
    def stats(url, headers):
        return STATE_PR_STATS if "aoi=72" in url else STATE_CA_STATS

    def dsci(url, headers):
        return STATE_PR_DSCI if "aoi=72" in url else STATE_CA_DSCI

    return {
        "StateStatistics/GetDroughtSeverityStatisticsByAreaPercent": stats,
        "StateStatistics/GetDSCI": dsci,
        "CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent": COUNTY_CA_STATS,
        "CountyStatistics/GetDSCI": COUNTY_CA_DSCI,
    }


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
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
    assert names == [
        "drought_county",
        "drought_history",
        "drought_state",
        "drought_status",
    ]
    assert all(tool.toolset == "drought-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: drought-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "drought",
        "drought county",
        "drought history",
        "drought state",
        "drought status",
    ]


def test_status_sources_no_network(tmp_path):
    store_mod = submodule("store")
    calls = []

    def fetch(url, headers):
        calls.append(url)
        raise AssertionError("status must not fetch")

    store = store_mod.DroughtStore(
        _services(tmp_path, request_timeout_seconds=11), fetcher=fetch, clock=lambda: NOW
    )
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "drought-desk"
    assert result["version"] == "0.1.0"
    assert result["verified_at"] == "2027-01-02"
    assert "50 states" in result["coverage"]
    assert result["limits"]["weeks_max"] == 52
    assert result["limits"]["counties_max"] == 25
    assert result["settings"] == {"request_timeout_seconds": 11}
    sources = result["sources"]
    assert sources["usdm"]["status"] == "verified"
    assert sources["usdm"]["endpoint"] == "https://usdmdataservices.unl.edu/api/"
    assert "GetDSCI" in sources["usdm"]["notes"]
    assert "404" in sources["usdm"]["notes"]
    assert sources["canada"]["status"] == "link_only"
    assert sources["canada"]["reachable_from_host"] is False
    assert "agriculture.canada.ca" in sources["canada"]["url"]
    assert any("cumulative" in line for line in result["caveats"])
    assert any("not a forecast" in line for line in result["caveats"])
    assert any("prevail" in line for line in result["disclaimers"])
    assert calls == []


def test_state_latest_normalization_and_params(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes_state())
    store = store_mod.DroughtStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    result = store.state(state="california")
    assert result["ok"] is True
    assert result["source"] == "U.S. Drought Monitor"
    assert result["state"] == "CA"
    assert result["state_name"] == "California"
    assert result["state_fips"] == "06"
    assert result["date"] == "2026-12-29"
    assert result["valid_start"] == "2026-12-29"
    assert result["valid_end"] == "2027-01-04"
    assert result["categories"] == {"d0": 11.85, "d1": 2.92, "d2": 0.0, "d3": 0.0, "d4": 0.0}
    assert result["none_percent"] == 88.15
    assert result["any_drought_percent"] == 11.85
    assert result["severe_plus_percent"] == 0.0
    assert result["dsci"] == 15
    assert "traditional" in result["note"]
    assert "not a forecast" in result["note"]

    assert len(calls) == 2
    stats_url, headers = calls[0]
    parsed = urllib.parse.urlsplit(stats_url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "usdmdataservices.unl.edu"
    assert parsed.path == "/api/StateStatistics/GetDroughtSeverityStatisticsByAreaPercent"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {
        "aoi": ["06"],
        "startDate": ["11/18/2026"],
        "endDate": ["1/2/2027"],
        "statisticsType": ["1"],
    }
    assert headers["User-Agent"].startswith("EvaDroughtDesk/0.1")
    assert headers["Accept"] == "application/json"
    dsci_url = calls[1][0]
    dsci_parsed = urllib.parse.urlsplit(dsci_url)
    assert dsci_parsed.path == "/api/StateStatistics/GetDSCI"
    assert urllib.parse.parse_qs(dsci_parsed.query) == {
        "aoi": ["06"],
        "StartDate": ["11/18/2026"],
        "EndDate": ["1/2/2027"],
    }

    # 2-digit FIPS input resolves to the same state id.
    fips_result = store.state(state="6")
    assert fips_result["state"] == "CA"
    assert fips_result["state_fips"] == "06"

    # Puerto Rico is covered.
    pr = store.state(state="PR")
    assert pr["state"] == "PR"
    assert pr["state_name"] == "Puerto Rico"
    assert pr["state_fips"] == "72"
    assert pr["categories"]["d0"] == 66.87
    assert pr["dsci"] == 125

    for bad in ("ZZ", "California Republic", "Mexico", "", "60"):
        with pytest.raises(store_mod.DroughtError) as info:
            store.state(state=bad)
        assert info.value.reason == "invalid_state"


def test_state_empty_and_dsci_degrade(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {"StateStatistics/GetDroughtSeverityStatisticsByAreaPercent": []}
    )
    store = store_mod.DroughtStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    with pytest.raises(store_mod.DroughtError) as info:
        store.state(state="CA")
    assert info.value.reason == "not_found"

    def stats_only(url, headers):
        if "GetDSCI" in url:
            raise RuntimeError("dsci down")
        return STATE_CA_STATS

    fetch2, calls2 = _fetcher(
        {
            "StateStatistics/GetDroughtSeverityStatisticsByAreaPercent": stats_only,
            "StateStatistics/GetDSCI": stats_only,
        }
    )
    store2 = store_mod.DroughtStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    degraded = store2.state(state="CA")
    assert degraded["dsci"] is None
    assert "dsci_error" in degraded
    assert "request failed" in degraded["dsci_error"]
    assert len(calls2) == 2


def test_history_up_to_52_weeks(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes_state())
    store = store_mod.DroughtStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)
    result = store.history(state="CA", weeks=2)
    assert result["ok"] is True
    assert result["state"] == "CA"
    assert result["weeks"] == 2
    assert result["count"] == 2
    assert result["first_date"] == "2026-12-22"
    assert result["last_date"] == "2026-12-29"
    assert [point["date"] for point in result["points"]] == ["2026-12-22", "2026-12-29"]
    assert result["points"][1] == {
        "date": "2026-12-29",
        "d0": 11.85,
        "d1": 2.92,
        "d2": 0.0,
        "d3": 0.0,
        "d4": 0.0,
        "none_percent": 88.15,
        "dsci": 15,
    }
    assert result["points"][0]["dsci"] == 23
    stats_query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert stats_query["startDate"] == ["12/12/2026"]
    assert stats_query["endDate"] == ["1/2/2027"]

    clamped = store.history(state="CA", weeks=99)
    assert clamped["weeks"] == 52
    expected_start = (datetime(2027, 1, 2, tzinfo=UTC) - timedelta(days=52 * 7 + 7)).date()
    clamped_query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-2][0]).query)
    assert clamped_query["startDate"] == [
        f"{expected_start.month}/{expected_start.day}/{expected_start.year}"
    ]

    fetch_empty, _ = _fetcher({"StateStatistics/GetDroughtSeverityStatisticsByAreaPercent": []})
    store_empty = store_mod.DroughtStore(
        _services(tmp_path), fetcher=fetch_empty, clock=lambda: NOW
    )
    with pytest.raises(store_mod.DroughtError) as info:
        store_empty.history(state="CA", weeks=4)
    assert info.value.reason == "not_found"


def test_county_lookup_and_state_listing(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes_state())
    store = store_mod.DroughtStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    single = store.county(county_fips="06037")
    assert single["ok"] is True
    assert single["county_fips"] == "06037"
    assert single["county"] == "Los Angeles County"
    assert single["state"] == "CA"
    assert single["state_name"] == "California"
    assert single["date"] == "2026-12-29"
    assert single["categories"] == {"d0": 0.0, "d1": 0.0, "d2": 0.0, "d3": 0.0, "d4": 0.0}
    assert single["any_drought_percent"] == 0.0
    assert single["severe_plus_percent"] == 0.0
    assert single["dsci"] == 0
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0]).query)
    assert query["aoi"] == ["06037"]
    assert "CountyStatistics" in calls[0][0]

    # 4-digit FIPS is zero-padded.
    padded = store.county(county_fips="6037")
    assert padded["county_fips"] == "06037"
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[2][0]).query)["aoi"] == ["06037"]

    listing = store.county(state="CA", limit=2)
    assert listing["state"] == "CA"
    assert listing["state_name"] == "California"
    assert listing["date"] == "2026-12-29"
    assert listing["total_counties"] == 3
    assert listing["count"] == 2
    assert listing["truncated"] is True
    assert [item["county"] for item in listing["counties"]] == [
        "Sacramento County",
        "Alameda County",
    ]
    sac = listing["counties"][0]
    assert sac["county_fips"] == "06067"
    assert sac["any_drought_percent"] == 10.0
    assert sac["severe_plus_percent"] == 0.0
    assert sac["dsci"] == 14
    listing_query = urllib.parse.parse_qs(urllib.parse.urlsplit(calls[-2][0]).query)
    assert listing_query["aoi"] == ["CA"]

    filtered = store.county(state="CA", county="sac", limit=5)
    assert filtered["county_filter"] == "sac"
    assert filtered["count"] == 1
    assert filtered["counties"][0]["county"] == "Sacramento County"

    none_match = store.county(state="CA", county="nowhere")
    assert none_match["count"] == 0
    assert none_match["total_counties"] == 3
    assert none_match["counties"] == []


def test_county_validation_and_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(_routes_state())
    store = store_mod.DroughtStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    cases = [
        ({"county_fips": "06037", "state": "CA"}, "invalid_query"),
        ({}, "invalid_query"),
        ({"county_fips": "99999"}, "invalid_county"),
        ({"county_fips": "abc"}, "invalid_county"),
        ({"county_fips": "06037", "county": "Los Angeles"}, "invalid_query"),
        ({"state": "ZZ"}, "invalid_state"),
    ]
    for kwargs, expected in cases:
        with pytest.raises(store_mod.DroughtError) as info:
            store.county(**kwargs)
        assert info.value.reason == expected
    assert calls == []

    fetch_empty, _ = _fetcher(
        {"CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent": []}
    )
    store_empty = store_mod.DroughtStore(
        _services(tmp_path), fetcher=fetch_empty, clock=lambda: NOW
    )
    with pytest.raises(store_mod.DroughtError) as info:
        store_empty.county(county_fips="06037")
    assert info.value.reason == "not_found"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {"urls": []}

    def fake_urlopen(request, timeout=None):
        captured["urls"].append(request.full_url)
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(STATE_CA_STATS)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    store = store_mod.DroughtStore(
        _services(tmp_path, request_timeout_seconds=9), clock=lambda: NOW
    )
    result = store.state(state="CA")
    assert result["date"] == "2026-12-29"
    assert len(captured["urls"]) == 2
    assert captured["urls"][0].startswith(
        "https://usdmdataservices.unl.edu/api/StateStatistics/"
        "GetDroughtSeverityStatisticsByAreaPercent?"
    )
    assert captured["headers"]["user-agent"].startswith("EvaDroughtDesk/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"

    def http_error(request, timeout=None):
        raise store_mod.urllib.error.HTTPError(request.full_url, 500, "server error", {}, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.DroughtError) as info:
        store.state(state="CA")
    assert info.value.reason == "http" and "HTTP 500" in str(info.value)

    def url_error(request, timeout=None):
        raise store_mod.urllib.error.URLError("no route")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.DroughtError) as info:
        store.state(state="CA")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"not json"),
    )
    with pytest.raises(store_mod.DroughtError) as info:
        store.state(state="CA")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(STATE_CA_STATS),
    )
    with pytest.raises(store_mod.DroughtError) as info:
        store.state(state="CA")
    assert info.value.reason == "too_large"


def test_tool_handlers_toolerror_and_params_validation(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    bad_state = tools_mod.state(services, tools_mod.StateParams(state="ZZ"))
    assert isinstance(bad_state, ToolError)
    assert bad_state.details["reason"] == "invalid_state"

    bad_county = tools_mod.county(services, tools_mod.CountyParams())
    assert isinstance(bad_county, ToolError)
    assert bad_county.details["reason"] == "invalid_query"

    def boom_state(self, *args, **kwargs):
        raise store_mod.DroughtError("USDM: HTTP 503.", reason="http")

    monkeypatch.setattr(store_mod.DroughtStore, "state", boom_state)
    failed = tools_mod.state(services, tools_mod.StateParams(state="CA"))
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "http"
    assert "503" in str(failed.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.DroughtStore, "history", kaboom)
    generic = tools_mod.history(services, tools_mod.HistoryParams(state="CA"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    status_ok = tools_mod.status(services)
    assert isinstance(status_ok, dict) and status_ok["ok"] is True

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.StateParams()
    with pytest.raises(ValidationError):
        tools_mod.StateParams(state="")
    with pytest.raises(ValidationError):
        tools_mod.HistoryParams(state="CA", weeks=53)
    with pytest.raises(ValidationError):
        tools_mod.HistoryParams(state="CA", weeks=0)
    with pytest.raises(ValidationError):
        tools_mod.CountyParams(county_fips="06037", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.CountyParams(county_fips="06037", extra_key="nope")
    assert tools_mod.HistoryParams(state="CA").weeks == 12
    assert tools_mod.CountyParams().limit == 15
    assert tools_mod.CountyParams().county_fips is None


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="drought-desk", services=services)

    root_cmd = _cli_handler(module, "drought")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva drought status" in root_result.text

    status_cmd = _cli_handler(module, "drought status")
    plain = status_cmd(ctx, {})
    assert plain.status == 0
    assert "usdm: verified" in plain.text
    assert "canada: link_only" in plain.text
    as_json = status_cmd(ctx, {"json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["verified_at"] == "2027-01-02"

    def fake_get(self, source, url, params=None):
        query = dict(params or [])
        if url.endswith("/StateStatistics/GetDroughtSeverityStatisticsByAreaPercent"):
            return STATE_PR_STATS if query.get("aoi") == "72" else STATE_CA_STATS
        if url.endswith("/StateStatistics/GetDSCI"):
            return STATE_PR_DSCI if query.get("aoi") == "72" else STATE_CA_DSCI
        if url.endswith("/CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent"):
            return COUNTY_CA_STATS
        if url.endswith("/CountyStatistics/GetDSCI"):
            return COUNTY_CA_DSCI
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.DroughtStore, "_get_json", fake_get)

    state_cmd = _cli_handler(module, "drought state")
    bad = state_cmd(ctx, {"state": "California Republic", "json": False})
    assert bad.status == 1 and bad.text.startswith("✗") and "Invalid state" in bad.text
    ca_plain = state_cmd(ctx, {"state": "CA", "json": False})
    assert ca_plain.status == 0
    assert "California" in ca_plain.text
    assert "2026-12-29" in ca_plain.text
    assert "11.85%" in ca_plain.text
    assert "DSCI 15" in ca_plain.text
    ca_json = state_cmd(ctx, {"state": "California", "json": True})
    assert json.loads(ca_json.text)["state"] == "CA"

    history_cmd = _cli_handler(module, "drought history")
    history_plain = history_cmd(ctx, {"state": "CA", "weeks": 2, "json": False})
    assert history_plain.status == 0
    assert "2026-12-22" in history_plain.text
    assert "2026-12-29" in history_plain.text
    history_json = history_cmd(ctx, {"state": "CA", "weeks": 2, "json": True})
    assert json.loads(history_json.text)["count"] == 2
    bad_history = history_cmd(ctx, {"state": "ZZ", "weeks": 2, "json": False})
    assert bad_history.status == 1 and bad_history.text.startswith("✗")

    county_cmd = _cli_handler(module, "drought county")
    single_plain = county_cmd(
        ctx,
        {"county_fips": "06037", "state": None, "county": None, "limit": 5, "json": False},
    )
    assert single_plain.status == 0
    assert "Los Angeles County" in single_plain.text
    assert "FIPS 06037" in single_plain.text
    list_json = county_cmd(
        ctx, {"county_fips": None, "state": "CA", "county": "sac", "limit": 5, "json": True}
    )
    assert json.loads(list_json.text)["count"] == 1
    bad_county = county_cmd(
        ctx,
        {"county_fips": None, "state": None, "county": None, "limit": 5, "json": False},
    )
    assert bad_county.status == 1 and bad_county.text.startswith("✗")
