"""Offline tests for SDK tool handlers, CLI commands and the dashboard service."""

from __future__ import annotations

import json

import pytest
from conftest import (
    FRED_KEY,
    FakeHttp,
    dashboard_routes,
    fred_route,
    fixture_json,
    fixture_text,
    json_response,
    submodule,
    text_response,
    treasury_xml_route,
)
from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.testing import FakeServices
from hermes_sdk.tools import ArgumentError


# ── declarations ────────────────────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {
        "macro_yield_curve",
        "macro_series",
        "macro_series_search",
        "macro_dashboard",
    }
    assert all(tool.toolset == "macro" for tool in tools.values())
    cli_names = {
        ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)
    }
    assert {"macro", "macro yield-curve", "macro dashboard", "macro series"} <= cli_names
    # Tool parameters are ToolParams models (every tool declares structured inputs).
    for model in (
        plugin_module.YieldCurveParams,
        plugin_module.SeriesParams,
        plugin_module.SeriesSearchParams,
        plugin_module.DashboardParams,
    ):
        assert issubclass(model, plugin_module.ToolParams)
    schema = tools["macro_series"].schema["parameters"]["properties"]
    assert {"series", "start", "end", "frequency", "aggregation", "limit"} <= set(schema)


# ── tools through TestHost ──────────────────────────────────────────────────


def test_macro_yield_curve_tool_latest(plugin_module, make_host):
    http = FakeHttp([treasury_xml_route()])
    host = make_host(secrets={}, http=http)
    with host:
        result = host.call_tool("macro_yield_curve", {})
    assert result["status"] == "ok"
    assert result["source"] == "us_treasury"
    assert result["delay"] == "eod"
    assert result["spreads"]["10y_2y"]["value"] == pytest.approx(0.23)
    assert result["spreads"]["10y_3m"]["value"] == pytest.approx(0.75)
    assert result["inversion_flag"] is False
    assert result["as_of"] == "2026-12-31"
    assert http.count("interest-rates/pages/xml") == 1


def test_macro_yield_curve_tool_date_and_weekend_fallback(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([treasury_xml_route()]))
    with host:
        exact = host.call_tool("macro_yield_curve", {"date": "2026-12-30"})
        weekend = host.call_tool("macro_yield_curve", {"date": "2026-12-27"})
    assert exact["as_of"] == "2026-12-30"
    assert exact["exact_match"] is True
    assert weekend["as_of"] == "2026-12-24"
    assert weekend["requested_date"] == "2026-12-27"
    assert weekend["exact_match"] is False


def test_macro_yield_curve_tool_returns_toolerror_on_bad_date(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([treasury_xml_route()]))
    with host:
        future = host.call_tool("macro_yield_curve", {"date": "2099-01-01"})
        bad = host.call_tool("macro_yield_curve", {"date": "not-a-date"})
    assert isinstance(future, ToolError)
    assert "future" in future.message
    assert future.details.get("reason") == "invalid_arguments"
    assert isinstance(bad, ToolError)
    assert "YYYY-MM-DD" in bad.message


def test_macro_yield_curve_tool_returns_toolerror_on_provider_failure(plugin_module, make_host):
    http = FakeHttp(
        [
            ("GET", "interest-rates/pages/xml", text_response("down", 503)),
            ("GET", "daily-treasury-rates.csv", text_response("down", 503)),
        ]
    )
    host = make_host(secrets={}, http=http)
    with host:
        result = host.call_tool("macro_yield_curve", {})
    assert isinstance(result, ToolError)
    assert "US Treasury" in result.message
    assert result.details.get("reason") == "unavailable"


def test_macro_series_tool_missing_key(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([]))
    with host:
        result = host.call_tool("macro_series", {"series": "UNRATE"})
    assert isinstance(result, ToolError)
    assert FRED_KEY in result.message
    assert "macro_yield_curve" in result.message
    assert result.details.get("reason") == "missing_api_key"


def test_macro_series_tool_with_key(plugin_module, make_host):
    http = FakeHttp([fred_route("UNRATE")])
    host = make_host(secrets={FRED_KEY: "tool-secret"}, http=http)
    with host:
        result = host.call_tool(
            "macro_series",
            {"series": "unemployment", "start": "2024-12-01", "limit": 5},
        )
    assert result["status"] == "ok"
    assert result["series_id"] == "UNRATE"
    assert result["observations"][-1] == {"date": "2026-11-01", "value": 4.0}
    assert "tool-secret" not in json.dumps(result)
    assert "observation_start=2024-12-01" in http.requests[0]["url"]


def test_macro_series_tool_rejects_invalid_arguments(plugin_module, make_host):
    host = make_host(secrets={FRED_KEY: "k"}, http=FakeHttp([]))
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("macro_series", {"series": "UNRATE", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("macro_series", {"series": "UNRATE", "unknown": 1})


def test_macro_series_tool_maps_unknown_series(plugin_module, make_host):
    routes = [
        ("GET", "series_id=NOPE", json_response(fixture_json("fred_error_bad_series.json"), 400))
    ]
    host = make_host(secrets={FRED_KEY: "k"}, http=FakeHttp(routes))
    with host:
        result = host.call_tool("macro_series", {"series": "NOPE"})
    assert isinstance(result, ToolError)
    assert "no such series" in result.message
    assert result.details.get("reason") == "unknown_series"


def test_macro_series_search_tool(plugin_module, make_host):
    routes = [
        ("GET", "series/search", json_response(fixture_json("fred_search_unemployment.json")))
    ]
    host = make_host(secrets={FRED_KEY: "k"}, http=FakeHttp(routes))
    with host:
        result = host.call_tool("macro_series_search", {"query": "unemployment", "limit": 3})
    assert result["count"] == 3
    assert result["results"][0]["series_id"] == "UNRATE"


def test_macro_series_search_tool_missing_key(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([]))
    with host:
        result = host.call_tool("macro_series_search", {"query": "unemployment"})
    assert isinstance(result, ToolError)
    assert FRED_KEY in result.message
    assert result.details.get("reason") == "missing_api_key"


def test_macro_dashboard_tool_with_key(plugin_module, make_host):
    http = FakeHttp(dashboard_routes())
    host = make_host(secrets={FRED_KEY: "k"}, http=http)
    with host:
        result = host.call_tool("macro_dashboard", {})
    assert result["fred_key_configured"] is True
    assert result["yield_curve"]["status"] == "ok"
    assert result["labour"]["unemployment"]["status"] == "ok"
    assert result["labour"]["unemployment"]["sahm"]["status"] == "ok"
    assert result["inflation"]["cpi"]["yoy_pct"] == pytest.approx(3.73)
    assert result["inflation"]["core_pce"]["yoy_pct"] == pytest.approx(3.41)
    assert result["recession_watch"]["evaluated"] == 2
    assert result["policy_rate"]["value"] == pytest.approx(4.14)


def test_macro_dashboard_tool_without_key_keeps_yield_curve(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([treasury_xml_route()]))
    with host:
        result = host.call_tool("macro_dashboard", {})
    assert result["fred_key_configured"] is False
    assert result["yield_curve"]["status"] == "ok"
    unemployment = result["labour"]["unemployment"]
    assert unemployment["status"] == "unavailable"
    assert unemployment["reason"] == "missing_api_key"
    assert FRED_KEY in unemployment["error"]
    assert result["inflation"]["cpi"]["status"] == "unavailable"
    assert result["recession_watch"]["evaluated"] == 1
    assert result["recession_watch"]["signals"][1]["status"] == "unavailable"


# ── dashboard service orchestration ─────────────────────────────────────────


def test_dashboard_service_handles_one_failed_series(plugin_module, build_service):
    routes = [
        treasury_xml_route(),
        ("GET", "series_id=UNRATE", text_response("FRED down", 503)),
        fred_route("ICSA"),
        fred_route("CPIAUCSL"),
        fred_route("PCEPILFE"),
        fred_route("PAYEMS"),
        fred_route("DFF"),
    ]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    dashboard = service.dashboard()
    assert dashboard["yield_curve"]["status"] == "ok"
    unemployment = dashboard["labour"]["unemployment"]
    assert unemployment["status"] == "unavailable"
    assert unemployment["reason"] == "unavailable"
    assert "503" in unemployment["error"]
    # The rest of the dashboard still computes.
    assert dashboard["labour"]["claims"]["status"] == "ok"
    assert dashboard["inflation"]["core_pce"]["status"] == "ok"
    assert dashboard["policy_rate"]["status"] == "ok"
    signals = dashboard["recession_watch"]["signals"]
    assert signals[0]["triggered"] is False
    assert signals[1]["name"] == "sahm_rule"
    assert signals[1]["status"] == "unavailable"
    assert signals[1]["triggered"] is None
    assert dashboard["recession_watch"]["evaluated"] == 1


def test_dashboard_service_survives_treasury_failure(plugin_module, build_service):
    routes = [
        ("GET", "interest-rates/pages/xml", text_response("down", 503)),
        ("GET", "daily-treasury-rates.csv", text_response("down", 503)),
        fred_route("UNRATE"),
        fred_route("ICSA"),
        fred_route("CPIAUCSL"),
        fred_route("PCEPILFE"),
        fred_route("PAYEMS"),
        fred_route("DFF"),
    ]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    dashboard = service.dashboard()
    assert dashboard["yield_curve"]["status"] == "unavailable"
    assert "US Treasury" in dashboard["yield_curve"]["error"]
    assert dashboard["labour"]["unemployment"]["status"] == "ok"
    assert dashboard["recession_watch"]["signals"][0]["status"] == "unavailable"
    assert dashboard["recession_watch"]["signals"][1]["triggered"] is False
    assert dashboard["recession_watch"]["evaluated"] == 1


def test_dashboard_service_no_key_and_no_treasury_is_an_error(plugin_module, build_service):
    routes = [
        ("GET", "interest-rates/pages/xml", text_response("down", 503)),
        ("GET", "daily-treasury-rates.csv", text_response("down", 503)),
    ]
    service, _, _ = build_service(routes)
    with pytest.raises(Exception) as info:
        service.dashboard()
    assert "Macro dashboard unavailable" in str(info.value)
    assert getattr(info.value, "reason", None) == "unavailable"


def test_dashboard_service_with_key_but_everything_fails_is_an_error(plugin_module, build_service):
    routes = [
        ("GET", "interest-rates/pages/xml", text_response("down", 503)),
        ("GET", "daily-treasury-rates.csv", text_response("down", 503)),
        ("GET", "series_id=", text_response("FRED down", 503)),
    ]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    with pytest.raises(Exception) as info:
        service.dashboard()
    assert "Macro dashboard unavailable" in str(info.value)


def test_dashboard_service_no_key_says_unavailable(plugin_module, build_service):
    service, http, _ = build_service([treasury_xml_route()])
    dashboard = service.dashboard()
    assert dashboard["yield_curve"]["status"] == "ok"
    assert dashboard["fred_key_configured"] is False
    assert dashboard["labour"]["unemployment"]["reason"] == "missing_api_key"
    assert FRED_KEY in dashboard["labour"]["unemployment"]["error"]
    # Only the Treasury endpoint was called; no FRED requests were attempted.
    assert all("api.stlouisfed.org" not in url for url in http.urls())


# ── CLI ─────────────────────────────────────────────────────────────────────


def test_cli_root_help(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([]))
    with host:
        result = host.run_command("macro", [])
    assert result.status == 0
    assert "yield-curve" in result.text
    assert "dashboard" in result.text
    assert "series" in result.text


def test_cli_yield_curve(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([treasury_xml_route()]))
    with host:
        result = host.run_command("macro yield-curve", [])
    assert result.status == 0
    assert "US Treasury par yield curve — as of 2026-12-31" in result.text
    assert "10y" in result.text and "5.21" in result.text
    assert "10y-2y: +0.23 pp (not inverted)" in result.text
    assert "10y-3m: +0.75 pp (not inverted)" in result.text
    assert "not investment advice" in result.text


def test_cli_yield_curve_with_date_shows_fallback_note(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([treasury_xml_route()]))
    with host:
        result = host.run_command("macro yield-curve", ["--date", "2026-12-27"])
    assert result.status == 0
    assert "as of 2026-12-24" in result.text
    assert "Requested 2026-12-27" in result.text


def test_cli_yield_curve_failure_status(plugin_module, make_host):
    http = FakeHttp(
        [
            ("GET", "interest-rates/pages/xml", text_response("down", 503)),
            ("GET", "daily-treasury-rates.csv", text_response("down", 503)),
        ]
    )
    host = make_host(secrets={}, http=http)
    with host:
        result = host.run_command("macro yield-curve", [])
    assert result.status == 1
    assert "US Treasury" in result.text


def test_cli_series_with_key(plugin_module, make_host):
    http = FakeHttp([fred_route("UNRATE")])
    host = make_host(secrets={FRED_KEY: "k"}, http=http)
    with host:
        result = host.run_command("macro series", ["UNRATE", "--limit", "5"])
    assert result.status == 0
    assert "UNRATE — Unemployment Rate (percent)" in result.text
    assert "24 observations" in result.text
    assert "2026-11-01" in result.text
    assert "Showing the latest 40 of 24" not in result.text
    assert "2024-12-01" in result.text


def test_cli_series_missing_key(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([]))
    with host:
        result = host.run_command("macro series", ["UNRATE"])
    assert result.status == 1
    assert FRED_KEY in result.text
    assert "macro_yield_curve" in result.text


def test_cli_series_bad_frequency(plugin_module, make_host):
    host = make_host(secrets={FRED_KEY: "k"}, http=FakeHttp([]))
    with host:
        result = host.run_command(
            "macro series", ["UNRATE", "--frequency", "fortnightly"]
        )
    assert result.status == 1
    assert "Unknown frequency" in result.text


def test_cli_dashboard_with_key(plugin_module, make_host):
    http = FakeHttp(dashboard_routes())
    host = make_host(secrets={FRED_KEY: "k"}, http=http)
    with host:
        result = host.run_command("macro dashboard", [])
    assert result.status == 0
    text = result.text
    assert "Recession watch" in text
    assert "Yield curve (US Treasury, as of 2026-12-31)" in text
    assert "10y-2y: +0.23 pp (not inverted)" in text
    assert "Unemployment (UNRATE): 4% (2026-11-01)" in text
    assert "Sahm-style check" in text and "not triggered" in text
    assert "Initial claims (ICSA): 188,000" in text
    assert "CPI (CPIAUCSL): +3.73% YoY" in text
    assert "Core PCE (PCEPILFE): +3.41% YoY" in text
    assert "Policy rate (DFF" in text and "4.14%" in text
    assert "Signals: 0 of 2 evaluated flagged" in text
    assert "not investment advice" in text


def test_cli_dashboard_without_key_degrades(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([treasury_xml_route()]))
    with host:
        result = host.run_command("macro dashboard", [])
    assert result.status == 0
    assert "Yield curve (US Treasury, as of 2026-12-31)" in result.text
    assert "Unemployment: unavailable" in result.text
    assert FRED_KEY in result.text
    assert "Signals: 0 of 1 evaluated flagged" in result.text
