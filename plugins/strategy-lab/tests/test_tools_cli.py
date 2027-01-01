"""Offline tests for SDK tool declarations, TestHost tool calls and the CLI."""

from __future__ import annotations

import datetime as dt
import json

import pytest
from conftest import (
    FakeHttp,
    coinbase_paged_route,
    fixture_path,
    submodule,
)

from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError

STATE_YAML = """\
version: 1
name: state_trend
indicators:
  fast: {type: sma, period: 5}
  slow: {type: sma, period: 15}
entry: {left: fast, op: ">", right: slow}
exit: {left: fast, op: "<", right: slow}
"""


def zigzag_csv(tmp_path, rows=160, name="zigzag.csv"):
    path = tmp_path / name
    lines = ["date,open,high,low,close,volume"]
    price = 100.0
    start = dt.date(2023, 11, 15)
    for index in range(rows):
        price *= 1.03 if (index // 6) % 2 == 0 else 0.97
        day = (start + dt.timedelta(days=index)).isoformat()
        lines.append(f"{day},{price!r},{price * 1.01!r},{price * 0.99!r},{price!r},1000")
    path.write_text("\n".join(lines) + "\n")
    return str(path)


# ── declarations ──────────────────────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {
        "strategy_list",
        "strategy_backtest",
        "strategy_walk_forward",
        "strategy_save",
        "strategy_get",
        "strategy_delete",
    }
    assert all(tool.toolset == "strategy" for tool in tools.values())
    for tool in tools.values():
        assert tool.summary and tool.__doc__
    cli_names = {
        ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)
    }
    assert {
        "strategy",
        "strategy list",
        "strategy backtest",
        "strategy walk-forward",
        "strategy save",
        "strategy show",
        "strategy delete",
    } <= cli_names
    for model in (
        plugin_module.ListParams,
        plugin_module.BacktestParams,
        plugin_module.WalkForwardParams,
        plugin_module.SaveParams,
        plugin_module.GetParams,
        plugin_module.DeleteParams,
    ):
        assert issubclass(model, plugin_module.ToolParams)

    backtest_props = tools["strategy_backtest"].schema["parameters"]["properties"]
    assert {
        "symbol", "strategy", "yaml", "data_path", "risk_off_data_path", "interval", "asset_class",
        "max_bars", "risk_off_symbol", "fees_bps", "slippage_bps", "initial_cash", "risk_free_rate",
        "include_trades", "include_fills", "include_equity_curve", "max_rows",
    } <= set(backtest_props)
    wf_props = tools["strategy_walk_forward"].schema["parameters"]["properties"]
    assert {
        "grid", "train_bars", "test_bars", "step_bars", "objective", "symbol", "strategy", "yaml",
        "data_path", "max_bars",
    } <= set(wf_props)
    save_props = tools["strategy_save"].schema["parameters"]["properties"]
    assert {"name", "yaml", "description", "overwrite"} <= set(save_props)
    assert "name" in tools["strategy_get"].schema["parameters"]["properties"]
    assert "name" in tools["strategy_delete"].schema["parameters"]["properties"]


# ── tools through TestHost ────────────────────────────────────────────────────


def test_tool_strategy_list(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.call_tool("strategy_list", {})
        compact = host.call_tool("strategy_list", {"include_yaml": False})
    assert [item["name"] for item in result["templates"]] == [
        "buy_hold", "ma_cross", "ma_trend", "rsi_mean_reversion", "dual_momentum",
    ]
    assert all(item["yaml"] for item in result["templates"])
    assert result["saved"] == [] and result["saved_count"] == 0
    schema = result["schema"]
    assert schema["version"] == 1
    assert "entry" in schema["top_level_keys"] and "risk_off" in schema["top_level_keys"]
    assert "cross_above" in schema["rules"] and "compare" in schema["rules"]
    assert "signal_timing" in result["execution_model"]
    assert all("yaml" not in item for item in compact["templates"])


def test_tool_strategy_backtest_with_csv(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.call_tool(
            "strategy_backtest",
            {
                "symbol": "SYN",
                "strategy": "ma_cross",
                "data_path": fixture_path("synthetic_daily.csv"),
                "fees_bps": 10.0,
                "slippage_bps": 5.0,
                "initial_cash": 10_000.0,
            },
        )
    assert isinstance(result, dict)
    assert result["symbol"] == "SYN"
    assert result["strategy"]["source"] == "template"
    assert result["data"]["source"] == "csv" and result["data"]["bars"] == 260
    assert result["metrics"]["trade_count"] == 2
    assert result["metrics"]["initial_equity"] == 10_000.0
    assert len(result["trades"]) == 2 and len(result["fills"]) == 5
    assert result["equity_summary"]["start_date"] == "2026-01-01"
    assert result["assumptions"]


def test_tool_strategy_backtest_argument_schema(plugin_module, make_host):
    host = make_host()
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("strategy_backtest", {"strategy": "ma_cross", "data_path": fixture_path("synthetic_daily.csv"), "fees_bps": -5})
        with pytest.raises(ArgumentError):
            host.call_tool("strategy_backtest", {"strategy": "ma_cross", "data_path": fixture_path("synthetic_daily.csv"), "asset_class": "bonds"})
        with pytest.raises(ArgumentError):
            host.call_tool("strategy_backtest", {"strategy": "ma_cross", "data_path": fixture_path("synthetic_daily.csv"), "unknown_key": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("strategy_backtest", {"strategy": "ma_cross", "data_path": fixture_path("synthetic_daily.csv"), "max_rows": 0})


def test_tool_strategy_backtest_tool_errors(plugin_module, make_host):
    host = make_host()
    with host:
        unknown = host.call_tool("strategy_backtest", {"strategy": "nope", "symbol": "BTC-USD"})
        missing = host.call_tool("strategy_backtest", {"strategy": "buy_hold"})
        both = host.call_tool("strategy_backtest", {"strategy": "buy_hold", "yaml": STATE_YAML, "symbol": "BTC-USD"})
        no_key = host.call_tool("strategy_backtest", {"strategy": "buy_hold", "symbol": "AAPL"})
    assert isinstance(unknown, ToolError) and unknown.details["reason"] == "unknown_strategy"
    assert "buy_hold" in unknown.message
    assert isinstance(missing, ToolError) and missing.details["reason"] == "invalid_arguments"
    assert isinstance(both, ToolError) and both.details["reason"] == "invalid_arguments"
    assert isinstance(no_key, ToolError) and no_key.details["reason"] == "data_unavailable"
    assert "EVA_FINANCE_TWELVE_DATA_API_KEY" in no_key.message


def test_tool_strategy_backtest_coinbase(plugin_module, make_host):
    http = FakeHttp([coinbase_paged_route()])
    host = make_host(http=http)
    with host:
        first = host.call_tool("strategy_backtest", {"symbol": "BTC-USD", "strategy": "buy_hold", "max_bars": 120})
        second = host.call_tool("strategy_backtest", {"symbol": "BTC-USD", "strategy": "buy_hold", "max_bars": 120})
    assert first["data"]["source"] == "coinbase"
    assert first["data"]["bars"] == 120
    assert first["data"]["cache"] == "miss"
    assert second["data"]["cache"] == "hit"
    assert http.count("/candles") == 1


def test_tool_strategy_save_get_delete(plugin_module, make_host):
    pipeline_yaml = STATE_YAML.replace("name: state_trend\n", "")
    host = make_host()
    with host:
        saved = host.call_tool("strategy_save", {"name": "my_state", "yaml": pipeline_yaml, "description": "Mine"})
        listed = host.call_tool("strategy_list", {"include_yaml": False})
        fetched = host.call_tool("strategy_get", {"name": "my_state"})
        run = host.call_tool(
            "strategy_backtest",
            {"strategy": "my_state", "data_path": fixture_path("synthetic_daily.csv")},
        )
        duplicate = host.call_tool("strategy_save", {"name": "my_state", "yaml": pipeline_yaml, "overwrite": False})
        mismatch = host.call_tool("strategy_save", {"name": "my_state", "yaml": STATE_YAML})
        deleted = host.call_tool("strategy_delete", {"name": "my_state"})
        after = host.call_tool("strategy_get", {"name": "my_state"})
        template = host.call_tool("strategy_get", {"name": "ma_cross"})
    assert saved["saved"] is True and saved["created"] is True
    assert saved["description"] == "Mine"
    assert [item["name"] for item in listed["saved"]] == ["my_state"]
    assert fetched["found"] is True and fetched["source"] == "saved"
    assert fetched["yaml"] == pipeline_yaml
    assert run["strategy"]["source"] == "saved" and run["strategy"]["name"] == "my_state"
    assert isinstance(duplicate, ToolError) and duplicate.details["reason"] == "already_exists"
    assert isinstance(mismatch, ToolError) and mismatch.details["reason"] == "invalid_strategy"
    assert deleted == {"deleted": True, "name": "my_state"}
    assert isinstance(after, ToolError) and after.details["reason"] == "not_found"
    assert template["source"] == "template" and template["saved"] is False


def test_tool_strategy_walk_forward(plugin_module, make_host, tmp_path):
    csv = zigzag_csv(tmp_path)
    host = make_host()
    with host:
        result = host.call_tool(
            "strategy_walk_forward",
            {
                "symbol": "ZIG",
                "yaml": STATE_YAML,
                "data_path": csv,
                "grid": {"indicators.fast.period": [2, 10]},
                "train_bars": 60,
                "test_bars": 30,
                "step_bars": 30,
                "objective": "total_return",
                "fees_bps": 0.0,
                "slippage_bps": 0.0,
                "initial_cash": 10_000.0,
            },
        )
        bad_grid = host.call_tool(
            "strategy_walk_forward",
            {
                "symbol": "ZIG",
                "yaml": STATE_YAML,
                "data_path": csv,
                "grid": {"indicators.missing.period": [2]},
                "train_bars": 60,
                "test_bars": 30,
            },
        )
        bad_value = host.call_tool(
            "strategy_walk_forward",
            {
                "symbol": "ZIG",
                "yaml": STATE_YAML,
                "data_path": csv,
                "grid": {"indicators.fast.period": []},
                "train_bars": 60,
                "test_bars": 30,
            },
        )
    block = result["walk_forward"]
    assert block["windows_total"] == 3 and block["windows_valid"] == 3
    assert block["windows"][0]["best_params"] == {"indicators.fast.period": 10.0}
    assert block["oos_aggregate"]["metrics"]["trade_count"] == 8
    assert block["oos_aggregate"]["positive_windows"] == 3
    assert block["grid"] == {"indicators.fast.period": [2.0, 10.0]}
    assert isinstance(bad_grid, ToolError) and bad_grid.details["reason"] == "invalid_arguments"
    assert "does not exist" in bad_grid.message
    assert isinstance(bad_value, ArgumentError) or (
        isinstance(bad_value, ToolError) and bad_value.details["reason"] == "invalid_arguments"
    )


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_root_help(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.run_command("strategy", [])
    assert result.status == 0
    assert "Usage: eva strategy" in result.text
    assert "walk-forward" in result.text and "backtest" in result.text


def test_cli_list_text_and_json(plugin_module, make_host):
    host = make_host()
    with host:
        text = host.run_command("strategy list", [])
        as_json = host.run_command("strategy list", ["--json"])
    assert text.status == 0
    assert "buy_hold" in text.text and "dual_momentum" in text.text
    assert "Saved strategies: none" in text.text
    data = json.loads(as_json.text)
    assert len(data["templates"]) == 5
    assert data["templates"][0]["yaml"].startswith("version: 1")
    assert "schema" in data


def test_cli_backtest_text_and_json(plugin_module, make_host):
    host = make_host()
    with host:
        text = host.run_command(
            "strategy backtest",
            ["SYN", "--strategy", "ma_cross", "--csv", fixture_path("synthetic_daily.csv")],
        )
        as_json = host.run_command(
            "strategy backtest",
            [
                "SYN", "--strategy", "ma_cross", "--csv", fixture_path("synthetic_daily.csv"),
                "--fees-bps", "0", "--slippage-bps", "0", "--initial-cash", "2500",
                "--risk-free-rate", "0.0", "--equity-curve", "--json",
            ],
        )
    assert text.status == 0
    assert "Equity:" in text.text and "Trades:" in text.text
    assert "Max drawdown:" in text.text and "Hypothetical backtest" in text.text
    assert "ma_cross" in text.text and "SYN" in text.text
    data = json.loads(as_json.text)
    assert data["costs"]["fees_bps"] == 0.0
    assert data["costs"]["slippage_bps"] == 0.0
    assert data["costs"]["initial_cash"] == 2500.0
    assert data["metrics"]["initial_equity"] == 2500.0
    assert data["metrics"]["risk_free_rate"] == 0.0
    assert len(data["equity_curve"]) == 260
    assert data["trades"] and data["fills"]


def test_cli_backtest_yaml_inline_and_file(plugin_module, make_host, tmp_path):
    path = tmp_path / "state.yaml"
    path.write_text(STATE_YAML)
    host = make_host()
    with host:
        inline = host.run_command(
            "strategy backtest",
            ["SYN", "--yaml", STATE_YAML, "--csv", fixture_path("synthetic_daily.csv"), "--json"],
        )
        from_file = host.run_command(
            "strategy backtest",
            ["SYN", "--yaml-file", str(path), "--csv", fixture_path("synthetic_daily.csv"), "--json"],
        )
        missing_file = host.run_command(
            "strategy backtest",
            ["SYN", "--yaml-file", str(tmp_path / "missing.yaml"), "--csv", fixture_path("synthetic_daily.csv")],
        )
    assert inline.status == 0 and from_file.status == 0
    assert json.loads(inline.text)["strategy"]["source"] == "inline"
    assert json.loads(from_file.text)["strategy"]["yaml"] == STATE_YAML
    assert missing_file.status == 1
    assert "not found" in missing_file.text.lower()


def test_cli_backtest_coinbase_and_risk_off_csv(plugin_module, make_host):
    http = FakeHttp([coinbase_paged_route()])
    host = make_host(http=http)
    with host:
        coinbase = host.run_command(
            "strategy backtest", ["BTC-USD", "--strategy", "buy_hold", "--max-bars", "120", "--json"]
        )
        dual = host.run_command(
            "strategy backtest",
            [
                "SYN", "--strategy", "dual_momentum",
                "--csv", fixture_path("synthetic_daily.csv"),
                "--risk-off-csv", fixture_path("synthetic_risk_off.csv"),
                "--risk-off", "TLT", "--json",
            ],
        )
    coin_data = json.loads(coinbase.text)
    assert coin_data["data"]["source"] == "coinbase"
    assert coin_data["data"]["bars"] == 120
    dual_data = json.loads(dual.text)
    assert dual_data["risk_off_data"]["symbol"] == "TLT"
    assert any(fill["asset"] == "risk_off" for fill in dual_data["fills"])


def test_cli_backtest_errors_exit_status(plugin_module, make_host):
    host = make_host()
    with host:
        no_strategy = host.run_command(
            "strategy backtest", ["SYN", "--csv", fixture_path("synthetic_daily.csv")]
        )
        unknown = host.run_command("strategy backtest", ["BTC-USD", "--strategy", "nope"])
        bad_yaml = host.run_command(
            "strategy backtest", ["BTC-USD", "--yaml", "version: 5\nentry: {always: true}\n"]
        )
    assert no_strategy.status == 1 and "Provide a strategy" in no_strategy.text
    assert unknown.status == 1 and "Unknown strategy" in unknown.text
    assert bad_yaml.status == 1 and "'version' must be 1" in bad_yaml.text


def test_cli_walk_forward_text_and_json(plugin_module, make_host, tmp_path):
    csv = zigzag_csv(tmp_path)
    host = make_host()
    with host:
        as_json = host.run_command(
            "strategy walk-forward",
            [
                "ZIG", "--yaml", STATE_YAML, "--csv", csv,
                "--grid", "indicators.fast.period=2,10",
                "--train-bars", "60", "--test-bars", "30", "--step-bars", "30",
                "--objective", "total_return", "--fees-bps", "0", "--slippage-bps", "0", "--json",
            ],
        )
        text = host.run_command(
            "strategy walk-forward",
            [
                "ZIG", "--yaml", STATE_YAML, "--csv", csv,
                "--grid", "indicators.fast.period=2,10",
                "--train-bars", "60", "--test-bars", "30", "--step-bars", "30",
                "--objective", "total_return", "--fees-bps", "0", "--slippage-bps", "0",
            ],
        )
        no_windows = host.run_command(
            "strategy walk-forward",
            [
                "ZIG", "--yaml", STATE_YAML, "--csv", csv,
                "--grid", "indicators.fast.period=10",
                "--train-bars", "60", "--test-bars", "30", "--step-bars", "30",
                "--no-windows", "--json",
            ],
        )
        bad_grid = host.run_command(
            "strategy walk-forward",
            ["ZIG", "--yaml", STATE_YAML, "--csv", csv, "--grid", "nonsense", "--train-bars", "60", "--test-bars", "30"],
        )
    assert as_json.status == 0
    block = json.loads(as_json.text)["walk_forward"]
    assert block["windows_valid"] == 3
    assert block["windows"][0]["best_params"] == {"indicators.fast.period": 10.0}
    assert block["oos_aggregate"]["metrics"]["trade_count"] == 8
    assert text.status == 0
    assert "Walk-forward:" in text.text and "OUT-OF-SAMPLE AGGREGATE" in text.text
    assert "BEST PARAMS" in text.text and "Grid:" in text.text
    assert "overfitting" in text.text.lower()
    assert json.loads(no_windows.text)["walk_forward"]["windows"] == []
    assert bad_grid.status == 1 and "path=value1,value2" in bad_grid.text


def test_cli_save_show_delete(plugin_module, make_host, tmp_path):
    path = tmp_path / "state.yaml"
    path.write_text(STATE_YAML.replace("name: state_trend\n", ""))
    host = make_host()
    with host:
        created = host.run_command(
            "strategy save", ["my_state", "--file", str(path), "--description", "From file"]
        )
        duplicate = host.run_command("strategy save", ["my_state", "--file", str(path), "--no-overwrite"])
        updated = host.run_command("strategy save", ["my_state", "--yaml", "entry: {always: true}\n"])
        shown = host.run_command("strategy show", ["my_state"])
        shown_json = host.run_command("strategy show", ["my_state", "--json"])
        template = host.run_command("strategy show", ["ma_cross"])
        deleted = host.run_command("strategy delete", ["my_state"])
        gone = host.run_command("strategy show", ["my_state"])
    assert created.status == 0 and "Created" in created.text
    assert duplicate.status == 1 and "already exists" in duplicate.text
    assert updated.status == 0 and "Updated" in updated.text
    assert shown.status == 0 and "entry: {always: true}" in shown.text
    shown_data = json.loads(shown_json.text)
    assert shown_data["source"] == "saved" and shown_data["saved"] is True
    assert template.status == 0 and "cross_above" in template.text
    assert deleted.status == 0 and "Deleted" in deleted.text
    assert gone.status == 1


def test_cli_save_validation_errors(plugin_module, make_host):
    host = make_host()
    with host:
        template_name = host.run_command("strategy save", ["buy_hold", "--yaml", "entry: {always: true}\n"])
        bad_name = host.run_command("strategy save", ["Bad Name", "--yaml", "entry: {always: true}\n"])
        bad_yaml = host.run_command("strategy save", ["mine", "--yaml", "indicators: {}\n"])
        unknown_delete = host.run_command("strategy delete", ["nothing_here"])
    assert template_name.status == 1 and "built-in template" in template_name.text
    assert bad_name.status == 1 and "lowercase" in bad_name.text.lower()
    assert bad_yaml.status == 1 and "needs an 'entry'" in bad_yaml.text
    assert unknown_delete.status == 1 and "No saved strategy" in unknown_delete.text


def test_cli_parse_grid_text_helper():
    cli = submodule("cli")
    errors = submodule("errors")
    assert cli.parse_grid_text("indicators.fast.period=10,20;indicators.slow.period=50") == {
        "indicators.fast.period": [10.0, 20.0],
        "indicators.slow.period": [50.0],
    }
    assert cli.parse_grid_text('{"indicators.fast.period": [5, 10]}') == {
        "indicators.fast.period": [5.0, 10.0]
    }
    for bad, fragment in (
        ("", "must not be empty"),
        ("nonsense", "path=value1,value2"),
        ("indicators.fast.period=abc", "not a number"),
        ("=1,2", "needs a path and at least one numeric value"),
        ("indicators.fast.period=", "needs a path and at least one numeric value"),
        ("[1, 2]", "needs the form"),
        ('{"indicators.fast.period": "x"}', "non-empty list"),
        ('{"indicators.fast.period": ["x"]}', "numbers only"),
    ):
        with pytest.raises(errors.StrategyError) as excinfo:
            cli.parse_grid_text(bad)
        assert fragment.lower() in str(excinfo.value).lower()
