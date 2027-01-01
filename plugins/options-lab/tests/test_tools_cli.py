"""Offline tests for SDK tool declarations, TestHost tool calls and the CLI."""

from __future__ import annotations

import json

import pytest
from conftest import (
    MARKETDATA_KEY,
    FakeHttp,
    cboe_route,
    deribit_routes,
    fixture_json,
    json_response,
    marketdata_route,
    submodule,
)

from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError


# ── declarations ────────────────────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {
        "options_chain",
        "options_summary",
        "options_greeks",
        "options_screener",
        "options_unusual",
    }
    assert all(tool.toolset == "options" for tool in tools.values())
    for tool in tools.values():
        assert tool.summary and tool.__doc__
    cli_names = {
        ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)
    }
    assert {
        "options",
        "options summary",
        "options chain",
        "options greeks",
        "options screener",
        "options unusual",
    } <= cli_names
    for model in (
        plugin_module.ChainParams,
        plugin_module.SummaryParams,
        plugin_module.GreeksParams,
        plugin_module.ScreenerParams,
        plugin_module.UnusualParams,
    ):
        assert issubclass(model, plugin_module.ToolParams)
    chain_schema = tools["options_chain"].schema["parameters"]["properties"]
    assert {"symbol", "expiry", "option_type", "limit", "offset", "min_dte", "max_dte"} <= set(chain_schema)
    greeks_schema = tools["options_greeks"].schema["parameters"]["properties"]
    assert {
        "symbol", "strike", "option_type", "expiry", "dte", "underlying_price",
        "market_price", "volatility", "risk_free_rate", "dividend_yield",
    } <= set(greeks_schema)
    screener_schema = tools["options_screener"].schema["parameters"]["properties"]
    assert {"strategy", "target_delta", "delta_tolerance", "min_open_interest", "min_volume"} <= set(screener_schema)


# ── tools through TestHost ──────────────────────────────────────────────────


def test_tool_options_chain(plugin_module, make_host):
    http = FakeHttp([cboe_route("AAPL")])
    host = make_host(secrets={}, http=http)
    with host:
        result = host.call_tool(
            "options_chain",
            {"symbol": "AAPL", "expiry": "2027-01-15", "option_type": "call", "limit": 5},
        )
    assert result["source"] == "cboe"
    assert result["delay"] == "delayed" and result["delay_minutes"] == 15
    assert result["as_of"] == "2026-12-31T21:52:45Z"
    assert result["count"] == 26 and result["returned"] == 5 and result["has_more"] is True
    assert result["rows"][0]["expiry"] == "2027-01-15"
    assert result["rows"][0]["type"] == "call"
    assert "delta" in result["rows"][0] and "iv" in result["rows"][0]
    assert http.count("/options/AAPL.json") == 1


def test_tool_options_summary_and_snapshot_history(plugin_module, make_host):
    http = FakeHttp([cboe_route("AAPL")])
    host = make_host(secrets={}, http=http)
    with host:
        first = host.call_tool("options_summary", {"symbol": "AAPL"})
        second = host.call_tool("options_summary", {"symbol": "AAPL"})
        filtered = host.call_tool("options_summary", {"symbol": "AAPL", "expiry": "2027-01-15"})
    assert first["source"] == "cboe" and first["delay"] == "delayed"
    assert first["totals"]["volume"] > 0
    assert first["iv_rank"]["status"] == "insufficient_history"
    assert first["iv_rank"]["samples"] == 1 and first["iv_rank"]["needed"] == 19
    assert first["snapshot"]["recorded"] is True
    assert second["iv_rank"]["samples"] == 1  # same-day upsert, not a second sample
    assert filtered["expiry_count"] == 1 and filtered["expiries"][0]["max_pain"] == 320
    assert http.count("/options/AAPL.json") == 1  # cached chain reused


def test_tool_options_greeks_standalone_and_lookup(plugin_module, make_host):
    http = FakeHttp([cboe_route("AAPL")])
    host = make_host(secrets={}, http=http)
    bs = submodule("bs")
    expected = bs.bs_greeks("call", 100.0, 100.0, 1.0, 0.04, 0.2)
    with host:
        standalone = host.call_tool(
            "options_greeks",
            {
                "underlying_price": 100.0, "strike": 100.0, "option_type": "call",
                "dte": 365, "volatility": 0.2, "risk_free_rate": 0.04,
            },
        )
        assert http.requests == []
        lookup = host.call_tool(
            "options_greeks",
            {"symbol": "AAPL", "strike": 335.0, "option_type": "call", "expiry": "2027-01-15"},
        )
    assert standalone["source"] == "black_scholes"
    assert standalone["fair_value"] == pytest.approx(expected["price"], abs=1e-5)
    assert standalone["delta"] == pytest.approx(expected["delta"], abs=1e-5)
    assert standalone["implied_volatility"] is None
    assert lookup["contract_symbol"] == "AAPL270115C00335000"
    assert lookup["quoted_price"] == pytest.approx(7.925)
    assert lookup["quoted_source"] == "chain_mid"
    assert lookup["provider_iv"] == pytest.approx(0.2336)
    assert lookup["implied_volatility"] is not None
    assert http.count("/options/AAPL.json") == 1


def test_tool_options_screener(plugin_module, make_host):
    http = FakeHttp([cboe_route("AAPL")])
    host = make_host(secrets={}, http=http)
    with host:
        cc = host.call_tool("options_screener", {"symbol": "AAPL", "limit": 3})
        csp = host.call_tool(
            "options_screener",
            {"symbol": "AAPL", "strategy": "cash_secured_put", "min_dte": 7, "max_dte": 60, "limit": 3},
        )
    assert cc["strategy"] == "covered_call" and cc["returned"] == 3
    assert all(c["type"] == "call" for c in cc["candidates"])
    assert cc["candidates"][0]["rank"] == 1
    assert csp["strategy"] == "cash_secured_put" and csp["returned"] == 3
    assert all(c["type"] == "put" for c in csp["candidates"])
    assert "not investment advice" in " ".join(cc["notes"])


def test_tool_options_unusual(plugin_module, make_host):
    http = FakeHttp([cboe_route("AAPL")])
    host = make_host(secrets={}, http=http)
    with host:
        result = host.call_tool(
            "options_unusual",
            {"symbol": "AAPL", "min_volume": 1000, "min_volume_oi_ratio": 1.0, "limit": 5},
        )
    assert result["returned"] == 5
    assert result["rows"][0]["unusual_rank"] == 1
    assert result["rows"][0]["volume_oi_ratio"] >= result["rows"][-1]["volume_oi_ratio"]
    assert "not a directional signal" in " ".join(result["notes"])


def test_tool_errors_and_argument_validation(plugin_module, make_host):
    failing_http = FakeHttp([cboe_route("AAPL", None, status=503)])
    host = make_host(secrets={}, http=failing_http)
    with host:
        failure = host.call_tool("options_chain", {"symbol": "AAPL"})
        bad_expiry = host.call_tool("options_summary", {"symbol": "AAPL", "expiry": "2027-1-5"})
        missing_key = host.call_tool("options_chain", {"symbol": "AAPL", "provider": "marketdata"})
        with pytest.raises(ArgumentError):
            host.call_tool("options_chain", {"symbol": "AAPL", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("options_greeks", {"strike": 100.0, "dte": -1})
        no_inputs = host.call_tool("options_greeks", {"strike": 100.0})
    assert isinstance(no_inputs, ToolError)
    assert no_inputs.details.get("reason") == "invalid_arguments"
    assert isinstance(failure, ToolError)
    assert "Could not fetch an option chain for AAPL" in failure.message
    assert failure.details.get("reason") == "unavailable"
    assert isinstance(bad_expiry, ToolError)
    assert "YYYY-MM-DD" in bad_expiry.message
    assert bad_expiry.details.get("reason") == "invalid_arguments"
    assert isinstance(missing_key, ToolError)
    assert MARKETDATA_KEY in missing_key.message
    assert missing_key.details.get("reason") == "missing_api_key"


def test_tool_marketdata_and_crypto_paths(plugin_module, make_host):
    md_http = FakeHttp(
        [cboe_route("AAPL", None, status=503), marketdata_route("AAPL")]
    )
    host = make_host(secrets={MARKETDATA_KEY: "tool-key"}, http=md_http)
    with host:
        md = host.call_tool("options_chain", {"symbol": "AAPL", "limit": 5})
    assert md["source"] == "marketdata" and md["fallback"] is True
    assert md["delay"] == "eod"
    assert "tool-key" not in json.dumps(md)

    btc_host = make_host(secrets={}, http=FakeHttp(deribit_routes("BTC")))
    with btc_host:
        btc = btc_host.call_tool("options_chain", {"symbol": "BTC", "limit": 5})
        btc_summary = btc_host.call_tool("options_summary", {"symbol": "ETH-USD", "provider": "deribit"})
    assert btc["source"] == "deribit" and btc["delay"] == "realtime"
    # ETH-USD needs ETH routes; without them the provider error surfaces as a ToolError.
    assert isinstance(btc_summary, ToolError)
    assert btc_summary.details.get("reason") == "unavailable"


def test_tool_screener_unsupported_assets(plugin_module, make_host):
    spx_host = make_host(secrets={}, http=FakeHttp([cboe_route("_SPX", "cboe_spx_20261231.json")]))
    with spx_host:
        spx = spx_host.call_tool("options_screener", {"symbol": "SPX"})
    assert isinstance(spx, ToolError) and spx.details.get("reason") == "unsupported"
    btc_host = make_host(secrets={}, http=FakeHttp(deribit_routes("BTC")))
    with btc_host:
        btc = btc_host.call_tool("options_screener", {"symbol": "BTC"})
    assert isinstance(btc, ToolError) and btc.details.get("reason") == "unsupported"


# ── CLI ─────────────────────────────────────────────────────────────────────


def test_cli_root_help(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([]))
    with host:
        result = host.run_command("options", [])
    assert result.status == 0
    for word in ("summary", "chain", "greeks", "screener", "unusual", "not investment advice"):
        assert word in result.text


def test_cli_summary(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([cboe_route("AAPL")]))
    with host:
        result = host.run_command("options summary", ["AAPL"])
    assert result.status == 0
    assert "AAPL option chain — underlying 336.63 USD" in result.text
    assert "cboe (delayed ~15m)" in result.text
    assert "put/call vol" in result.text
    assert "ATM IV (front expiry 2026-12-31, 0 DTE" in result.text
    assert "IV rank: insufficient history — 1/20 daily snapshots" in result.text
    assert "MAX PAIN" in result.text and "2027-01-15" in result.text
    assert "not investment advice" in result.text


def test_cli_chain_and_filters(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([cboe_route("AAPL")]))
    with host:
        result = host.run_command(
            "options chain",
            ["AAPL", "--expiry", "2027-01-15", "--type", "call", "--min-strike", "334", "--max-strike", "336"],
        )
        limited = host.run_command("options chain", ["AAPL", "--limit", "2"])
        bad = host.run_command("options chain", ["AAPL", "--limit", "0"])
    assert result.status == 0
    assert "AAPL270115C00335000" not in result.text  # CLI table shows strikes, not symbols
    assert "335" in result.text and "23.36%" in result.text and "provider" in result.text
    assert "filters matched 1" in result.text
    assert limited.status == 0 and "next_offset 2" in limited.text
    assert bad.status == 1 and "limit must be at least 1" in bad.text


def test_cli_chain_failure(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([cboe_route("AAPL", None, status=503)]))
    with host:
        result = host.run_command("options chain", ["AAPL"])
    assert result.status == 1
    assert "Could not fetch an option chain for AAPL" in result.text


def test_cli_greeks_standalone_and_lookup(plugin_module, make_host):
    http = FakeHttp([cboe_route("AAPL")])
    host = make_host(secrets={}, http=http)
    with host:
        standalone = host.run_command(
            "options greeks",
            ["--spot", "100", "--strike", "100", "--dte", "365", "--type", "call", "--vol", "0.2"],
        )
        lookup = host.run_command(
            "options greeks", ["AAPL", "--strike", "335", "--expiry", "2027-01-15", "--type", "call"]
        )
        missing_dte = host.run_command("options greeks", ["--spot", "100", "--strike", "100"])
        bad_vol = host.run_command(
            "options greeks", ["--spot", "100", "--strike", "100", "--dte", "30", "--vol", "25"]
        )
    assert standalone.status == 0
    assert "Fair value: 9.925" in standalone.text
    assert "DELTA" in standalone.text and "0.6179" in standalone.text
    assert "Implied volatility: not solved (no_market_price)" in standalone.text
    assert lookup.status == 0
    assert "Listed contract: AAPL270115C00335000" in lookup.text
    assert "Implied volatility (solved):" in lookup.text
    assert "not investment advice" in lookup.text
    assert missing_dte.status == 1 and "Provide --expiry YYYY-MM-DD or --dte N" in missing_dte.text
    assert bad_vol.status == 1 and "decimal fraction" in bad_vol.text


def test_cli_screener_and_unusual(plugin_module, make_host):
    host = make_host(secrets={}, http=FakeHttp([cboe_route("AAPL")]))
    with host:
        cc = host.run_command("options screener", ["AAPL", "--limit", "3"])
        csp = host.run_command(
            "options screener",
            ["AAPL", "--strategy", "cash_secured_put", "--min-dte", "7", "--max-dte", "60", "--limit", "2"],
        )
        unusual = host.run_command("options unusual", ["AAPL", "--min-volume", "1000", "--limit", "3"])
        with pytest.raises(__import__("argparse").ArgumentError):
            host.run_command("options screener", ["AAPL", "--strategy", "iron_condor"])
        missing = host.run_command("options screener", {"symbol": None})
    assert cc.status == 0
    assert "Strategy: covered_call" in cc.text
    assert "ANN STATIC" in cc.text and "DOWNSIDE" in cc.text
    assert "not investment advice" in cc.text
    assert csp.status == 0 and "Strategy: cash_secured_put" in csp.text
    assert unusual.status == 0
    assert "Unusual volume:" in unusual.text and "VOL/OI" in unusual.text
    assert missing.status == 1 and "Usage: eva options screener" in missing.text


def test_cli_screener_unsupported_and_help_errors(plugin_module, make_host):
    spx_host = make_host(secrets={}, http=FakeHttp([cboe_route("_SPX", "cboe_spx_20261231.json")]))
    with spx_host:
        result = spx_host.run_command("options screener", ["SPX"])
    assert result.status == 1
    assert "cash-settled" in result.text
    host = make_host(secrets={}, http=FakeHttp([]))
    with host:
        summary_missing = host.run_command("options summary", {"symbol": None})
        chain_missing = host.run_command("options chain", {"symbol": None})
        unusual_missing = host.run_command("options unusual", {"symbol": None})
    assert summary_missing.status == 1 and "Usage: eva options summary" in summary_missing.text
    assert chain_missing.status == 1 and "Usage: eva options chain" in chain_missing.text
    assert unusual_missing.status == 1 and "Usage: eva options unusual" in unusual_missing.text
