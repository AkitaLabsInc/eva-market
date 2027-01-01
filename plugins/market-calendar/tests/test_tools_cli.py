"""Offline SDK TestHost tests for the market-calendar tools and CLI commands."""

from __future__ import annotations

import json

import pytest

from conftest import (
    FRED_KEY,
    FakeCron,
    FakeHttp,
    calendar_routes,
    dividends_route,
    earnings_route,
    fomc_route,
    fred_route,
    quote_route,
    text_response,
)
from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError


# ── declarations ────────────────────────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {
        "calendar_fomc",
        "calendar_releases",
        "calendar_earnings",
        "calendar_dividends",
        "calendar_agenda",
        "calendar_reminders",
    }
    assert all(tool.toolset == "mkt_calendar" for tool in tools.values())
    cli_names = {
        ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)
    }
    assert {
        "mkt-calendar",
        "mkt-calendar agenda",
        "mkt-calendar fomc",
        "mkt-calendar releases",
        "mkt-calendar earnings",
        "mkt-calendar dividends",
        "mkt-calendar reminders",
    } <= cli_names
    for model in (
        plugin_module.FomcParams,
        plugin_module.ReleasesParams,
        plugin_module.EarningsParams,
        plugin_module.DividendsParams,
        plugin_module.AgendaParams,
        plugin_module.RemindersParams,
    ):
        assert issubclass(model, plugin_module.ToolParams)
    schemas = {
        name: set(tool.schema["parameters"]["properties"]) for name, tool in tools.items()
    }
    assert {"lookahead_days", "lookback_days"} <= schemas["calendar_fomc"]
    assert {
        "start",
        "end",
        "days_ahead",
        "days_back",
        "release",
        "limit",
    } <= schemas["calendar_releases"]
    assert {"start", "end", "days_ahead", "symbol", "limit"} <= schemas["calendar_earnings"]
    assert {"include_yield", "symbol"} <= schemas["calendar_dividends"]
    assert {"start", "days", "include"} <= schemas["calendar_agenda"]
    assert {
        "action",
        "kind",
        "symbol",
        "date",
        "time",
        "title",
        "minutes_before",
        "reminder_id",
        "deliver",
        "days_ahead",
    } <= schemas["calendar_reminders"]


# ── tools through TestHost ──────────────────────────────────────────────────────


def test_calendar_fomc_tool(make_host):
    host = make_host(http=FakeHttp([fomc_route()]), secrets={})
    with host:
        result = host.call_tool("calendar_fomc", {})
        near = host.call_tool("calendar_fomc", {"lookahead_days": 30, "lookback_days": 0})
    assert result["status"] == "ok"
    assert result["source"] == "federalreserve"
    assert result["count"] == 16
    assert result["next_meeting"]["label"] == "January 26-27, 2027"
    assert near["count"] == 1
    assert near["meetings"][0]["start_date"] == "2027-01-26"


def test_calendar_fomc_tool_schema_rejections(make_host):
    host = make_host(http=FakeHttp([fomc_route()]), secrets={})
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("calendar_fomc", {"lookahead_days": -1})
        with pytest.raises(ArgumentError):
            host.call_tool("calendar_fomc", {"lookahead_days": 5000})
        with pytest.raises(ArgumentError):
            host.call_tool("calendar_fomc", {"unknown": 1})


def test_calendar_releases_tool_missing_key(make_host):
    host = make_host(http=FakeHttp([]), secrets={})
    with host:
        result = host.call_tool("calendar_releases", {})
    assert isinstance(result, ToolError)
    assert FRED_KEY in result.message
    assert result.details.get("reason") == "missing_api_key"


def test_calendar_releases_tool_with_key(make_host):
    http = FakeHttp([fred_route()])
    host = make_host(http=http, secrets={FRED_KEY: "tool-secret"})
    with host:
        result = host.call_tool(
            "calendar_releases",
            {"start": "2027-01-01", "end": "2027-01-31", "release": "jobs"},
        )
    assert result["status"] == "ok"
    assert result["count"] == 1
    assert result["releases"][0]["date"] == "2027-01-08"
    assert result["releases"][0]["label"] == "JOBS"
    assert "tool-secret" not in json.dumps(result)
    assert "api_key=tool-secret" in http.requests[0]["url"]


def test_calendar_earnings_tool(make_host):
    host = make_host(http=FakeHttp([earnings_route()]), secrets={})
    with host:
        day = host.call_tool("calendar_earnings", {"start": "2027-01-28"})
        tmus = host.call_tool(
            "calendar_earnings", {"start": "2027-01-28", "symbol": "tmus"}
        )
    assert day["status"] == "ok"
    assert day["count"] == 12
    assert day["earnings"][0]["symbol"] == "GE"
    assert day["earnings"][0]["eps_forecast"] == pytest.approx(2.03)
    assert tmus["count"] == 1
    assert tmus["earnings"][0]["time_of_day"] == "after-hours"


def test_calendar_dividends_tool(make_host):
    http = FakeHttp([dividends_route(), quote_route()])
    host = make_host(http=http, secrets={})
    with host:
        with_yield = host.call_tool(
            "calendar_dividends", {"start": "2027-01-14", "symbol": "jout"}
        )
        without_yield = host.call_tool(
            "calendar_dividends",
            {"start": "2027-01-14", "symbol": "JOUT", "include_yield": False},
        )
    assert with_yield["count"] == 1
    row = with_yield["dividends"][0]
    assert row["symbol"] == "JOUT"
    assert row["ex_date"] == "2027-01-14"
    assert row["pay_date"] == "2027-01-28"
    assert row["dividend"] == pytest.approx(0.33)
    assert row["yield"] == pytest.approx(5.12)
    assert with_yield["yield_lookups"]["looked_up"] == 1
    assert without_yield["dividends"][0]["yield"] is None
    assert without_yield["yield_lookups"]["enabled"] is False
    assert http.count("/quote/") == 1


def test_calendar_agenda_tool(make_host):
    host = make_host(
        http=FakeHttp(calendar_routes()), secrets={FRED_KEY: "k" * 32}
    )
    with host:
        result = host.call_tool(
            "calendar_agenda", {"start": "2027-01-01", "days": 31}
        )
    assert result["status"] == "ok"
    assert result["counts"] == {
        "fomc": 1,
        "releases": 8,
        "earnings": 18,
        "dividends": 21,
        "total": 48,
    }
    assert len(result["days"]) == 8
    assert result["window"] == {"start": "2027-01-01", "end": "2027-01-31", "days": 31}


def test_calendar_agenda_tool_without_fred_key(make_host):
    host = make_host(
        http=FakeHttp([fomc_route(), earnings_route(), dividends_route()]), secrets={}
    )
    with host:
        result = host.call_tool(
            "calendar_agenda", {"start": "2027-01-01", "days": 31}
        )
    assert result["status"] == "partial"
    assert result["sources"]["releases"]["reason"] == "missing_api_key"
    assert result["counts"]["total"] == 40


def test_calendar_reminders_tool_flow(make_host):
    cron = FakeCron()
    host = make_host(
        http=FakeHttp([fomc_route(), earnings_route()]), secrets={}, cron=cron
    )
    with host:
        empty = host.call_tool("calendar_reminders", {"action": "list"})
        created = host.call_tool(
            "calendar_reminders", {"action": "create", "kind": "fomc"}
        )
        custom = host.call_tool(
            "calendar_reminders",
            {
                "action": "create",
                "kind": "custom",
                "date": "2027-01-15",
                "time": "09:00",
                "title": "Review portfolio",
            },
        )
        listed = host.call_tool("calendar_reminders", {"action": "list"})
        deleted = host.call_tool(
            "calendar_reminders",
            {
                "action": "delete",
                "reminder_id": created["reminder"]["job_id"],
            },
        )
        after = host.call_tool("calendar_reminders", {"action": "list"})
        missing_kind = host.call_tool("calendar_reminders", {"action": "create"})
        missing_id = host.call_tool("calendar_reminders", {"action": "delete"})
    assert empty["count"] == 0
    assert created["reminder"]["title"] == "FOMC meeting January 26-27, 2027"
    assert created["reminder"]["event_time"] == "13:30"
    assert custom["reminder"]["event_time"] == "09:00"
    assert listed["count"] == 2
    assert deleted["deleted"] is True
    assert after["count"] == 1
    assert isinstance(missing_kind, ToolError)
    assert missing_kind.details.get("reason") == "invalid_arguments"
    assert isinstance(missing_id, ToolError)
    assert missing_id.details.get("reason") == "invalid_arguments"


def test_calendar_reminders_tool_schema_rejections(make_host):
    host = make_host(http=FakeHttp([fomc_route()]), secrets={}, cron=FakeCron())
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("calendar_reminders", {"action": "explode"})
        with pytest.raises(ArgumentError):
            host.call_tool("calendar_reminders", {"action": "list", "minutes_before": 9999})


def test_tool_errors_are_mapped(make_host):
    host = make_host(
        http=FakeHttp([("GET", "fomccalendars.htm", text_response("down", 503))]),
        secrets={},
    )
    with host:
        failed = host.call_tool("calendar_fomc", {})
    assert isinstance(failed, ToolError)
    assert failed.details.get("reason") == "unavailable"
    assert "Federal Reserve" in failed.message

    host2 = make_host(http=FakeHttp([earnings_route()]), secrets={})
    with host2:
        bad_date = host2.call_tool("calendar_earnings", {"start": "2027-99-99"})
        bad_symbol = host2.call_tool(
            "calendar_earnings", {"start": "2027-01-28", "symbol": "BAD SYMBOL"}
        )
    assert isinstance(bad_date, ToolError)
    assert bad_date.details.get("reason") == "invalid_arguments"
    assert "YYYY-MM-DD" in bad_date.message or "valid calendar date" in bad_date.message
    assert isinstance(bad_symbol, ToolError)
    assert bad_symbol.details.get("reason") == "invalid_arguments"


# ── CLI ─────────────────────────────────────────────────────────────────────────


def test_cli_root_help(make_host):
    host = make_host(http=FakeHttp([]), secrets={})
    with host:
        result = host.run_command("mkt-calendar", [])
    assert result.status == 0
    assert "Usage: eva mkt-calendar agenda" in result.text
    assert "reminders" in result.text


def test_cli_agenda(make_host):
    host = make_host(http=FakeHttp(calendar_routes()), secrets={FRED_KEY: "k" * 32})
    with host:
        result = host.run_command(
            "mkt-calendar agenda", ["--start", "2027-01-01", "--days", "31"]
        )
    assert result.status == 0
    assert "Market agenda — 2027-01-01 → 2027-01-31 (31 days)" in result.text
    assert "Friday 2027-01-08" in result.text
    assert "JOBS: Employment Situation" in result.text
    assert "Totals: fomc 1, releases 8, earnings 18, dividends 21, all 48" in result.text


def test_cli_agenda_without_fred_key(make_host):
    host = make_host(
        http=FakeHttp([fomc_route(), earnings_route(), dividends_route()]), secrets={}
    )
    with host:
        result = host.run_command(
            "mkt-calendar agenda", ["--start", "2027-01-01", "--days", "31"]
        )
    assert result.status == 0
    assert "releases unavailable (missing_api_key)" in result.text
    assert FRED_KEY in result.text


def test_cli_fomc(make_host):
    host = make_host(http=FakeHttp([fomc_route()]), secrets={})
    with host:
        result = host.run_command("mkt-calendar fomc", [])
    assert result.status == 0
    assert "FOMC meetings — 2026-01-01 → 2028-01-01" in result.text
    assert "Next: January 26-27, 2027" in result.text
    assert "January 27-28, 2026" in result.text
    assert "minutes_released" in result.text
    assert "minutes yes (released 2026-02-18)" in result.text


def test_cli_fomc_invalid_arguments(make_host):
    host = make_host(http=FakeHttp([fomc_route()]), secrets={})
    with host:
        result = host.run_command("mkt-calendar fomc", ["--lookahead-days", "9999"])
    assert result.status == 1
    assert "Invalid arguments" in result.text


def test_cli_releases_missing_key_and_with_key(make_host):
    missing = make_host(http=FakeHttp([]), secrets={})
    with missing:
        failed = missing.run_command("mkt-calendar releases", [])
    assert failed.status == 1
    assert FRED_KEY in failed.text

    http = FakeHttp([fred_route()])
    host = make_host(http=http, secrets={FRED_KEY: "k" * 32})
    with host:
        result = host.run_command(
            "mkt-calendar releases",
            ["--start", "2027-01-01", "--end", "2027-01-31", "--release", "JOBS"],
        )
    assert result.status == 0
    assert "US macro releases — 2027-01-01 → 2027-01-31" in result.text
    assert "JOBS" in result.text
    assert "Employment Situation" in result.text
    assert "release_id 50" in result.text


def test_cli_earnings(make_host):
    host = make_host(http=FakeHttp([earnings_route()]), secrets={})
    with host:
        result = host.run_command(
            "mkt-calendar earnings", ["--start", "2027-01-28", "--symbol", "GE"]
        )
    assert result.status == 0
    assert "Nasdaq earnings — 2027-01-28 → 2027-01-28" in result.text
    assert "GE" in result.text and "GE Aerospace" in result.text
    assert "EPS" in result.text and "2.03" in result.text


def test_cli_dividends(make_host):
    http = FakeHttp([dividends_route(), quote_route()])
    host = make_host(http=http, secrets={})
    with host:
        result = host.run_command(
            "mkt-calendar dividends",
            ["--start", "2027-01-14", "--symbol", "JOUT"],
        )
        no_yield = host.run_command(
            "mkt-calendar dividends",
            ["--start", "2027-01-14", "--symbol", "JOUT", "--no-yield"],
        )
    assert result.status == 0
    assert "Nasdaq dividends — 2027-01-14 → 2027-01-14" in result.text
    assert "JOUT" in result.text and "0.33" in result.text
    assert "pay 2027-01-28" in result.text
    assert "yield 5.12%" in result.text
    assert "Yield lookups: 1 fetched, 1 rows with yield" in result.text
    assert no_yield.status == 0
    assert "yield —" in no_yield.text
    assert http.count("/quote/") == 1


def test_cli_reminders_flow(make_host):
    cron = FakeCron()
    host = make_host(
        http=FakeHttp([fomc_route(), earnings_route()]), secrets={}, cron=cron
    )
    with host:
        empty = host.run_command("mkt-calendar reminders", [])
        created = host.run_command("mkt-calendar reminders", ["create", "--kind", "fomc"])
        custom = host.run_command(
            "mkt-calendar reminders",
            [
                "create",
                "--kind",
                "custom",
                "--date",
                "2027-01-15",
                "--time",
                "09:00",
                "--title",
                "Call accountant",
            ],
        )
        listed = host.run_command("mkt-calendar reminders", ["list"])
        job_id = created.text.split("Created reminder ", 1)[1].split(":", 1)[0].strip()
        deleted = host.run_command("mkt-calendar reminders", ["delete", "--id", job_id])
    assert empty.status == 0
    assert "No market-calendar reminders" in empty.text
    assert created.status == 0
    assert "Created reminder" in created.text
    assert "FOMC meeting January 26-27, 2027" in created.text
    assert "2027-01-27 13:30" in created.text
    assert custom.status == 0 and "Call accountant" in custom.text
    assert listed.status == 0
    assert "Market-calendar reminders (2)" in listed.text
    assert "FOMC meeting January 26-27, 2027" in listed.text
    assert deleted.status == 0
    assert deleted.text.startswith("Deleted reminder ")
    assert len(cron.jobs) == 1


def test_cli_reminders_bad_requests(make_host):
    host = make_host(http=FakeHttp([fomc_route()]), secrets={}, cron=FakeCron())
    with host:
        missing_kind = host.run_command("mkt-calendar reminders", ["create"])
        missing_id = host.run_command("mkt-calendar reminders", ["delete"])
    assert missing_kind.status == 1
    assert "kind is required" in missing_kind.text
    assert missing_id.status == 1
    assert "reminder_id is required" in missing_id.text


def test_cli_bad_dates_and_include(make_host):
    host = make_host(http=FakeHttp([earnings_route()]), secrets={})
    with host:
        bad_earnings = host.run_command(
            "mkt-calendar earnings", ["--start", "2027-99-99"]
        )
        bad_include = host.run_command(
            "mkt-calendar agenda", ["--include", "fomc,weather"]
        )
    assert bad_earnings.status == 1
    assert "YYYY-MM-DD" in bad_earnings.text or "valid calendar date" in bad_earnings.text
    assert bad_include.status == 1
    assert "include must be" in bad_include.text


def test_cli_fomc_provider_failure(make_host):
    host = make_host(
        http=FakeHttp([("GET", "fomccalendars.htm", text_response("down", 503))]),
        secrets={},
    )
    with host:
        result = host.run_command("mkt-calendar fomc", [])
    assert result.status == 1
    assert "Federal Reserve" in result.text
