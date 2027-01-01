"""Offline end-to-end tests through TestHost: SDK tools and the `eva alerts` CLI."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import (
    CLOCK,
    COINBASE_TICKER,
    DenyDbPolicy,
    coinbase_candles_route,
    coinbase_ticker_route,
    fixture_json,
    json_response,
    kraken_ticker_route,
    submodule,
)

from hermes_sdk import CliResult, ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError


def setup_crypto(host, *, candles=None, ticker_payload=None, extra_routes=()):
    """Add the BTC-USD watch with a price rule and return its rule id."""
    watch = host.call_tool("alerts_watch", {"action": "add", "symbol": "BTC-USD", "label": "Bitcoin"})
    assert isinstance(watch, dict) and watch["created"] is True
    rule = host.call_tool(
        "alerts_rule",
        {
            "action": "add",
            "symbol": "BTC-USD",
            "type": "price_above",
            "threshold": 49000,
            "label": "BTC breakout",
        },
    )
    assert isinstance(rule, dict)
    return rule["rule"]["id"]


def cli_text(result):
    assert isinstance(result, CliResult), result
    return result.text


# ── declarations ───────────────────────────────────────────────────────────────


def test_tools_and_cli_commands_are_registered(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {"alerts_watch", "alerts_rule", "alerts_check", "alerts_history"}
    assert {tool.toolset for tool in tools.values()} == {"alerts"}
    assert all(tool.summary for tool in tools.values())
    commands = [ext for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)]
    names = {cmd.name for cmd in commands}
    assert {"alerts", "alerts watch", "alerts rule", "alerts check", "alerts history", "alerts schedule"} <= names
    # Parent commands are declared alongside their subcommands.
    assert "alerts" in names


def test_tool_schemas_are_strict(make_host):
    host, _ = make_host()
    with pytest.raises(ArgumentError):
        host.call_tool("alerts_watch", {"action": "list", "bogus": 1})
    with pytest.raises(ArgumentError):
        host.call_tool("alerts_rule", {"action": "add", "type": "not_a_type"})
    with pytest.raises(ArgumentError):
        host.call_tool("alerts_watch", {"action": "explode"})
    with pytest.raises(ArgumentError):
        host.call_tool("alerts_history", {"limit": "many"})


# ── alerts_watch tool ──────────────────────────────────────────────────────────


def test_watch_tool_add_list_remove_and_errors(make_host):
    host, _ = make_host()
    with host:
        listed = host.call_tool("alerts_watch", {"action": "list"})
        assert listed == {"watches": [], "count": 0}

        added = host.call_tool(
            "alerts_watch", {"action": "add", "symbol": "btc", "label": "Bitcoin"}
        )
        assert added["created"] is True
        assert added["watch"]["symbol"] == "BTC-USD"
        assert added["watch"]["asset_class"] == "crypto"
        assert added["watch"]["label"] == "Bitcoin"
        watch_id = added["watch"]["id"]

        fx = host.call_tool("alerts_watch", {"action": "add", "symbol": "EURUSD"})
        assert fx["watch"]["symbol"] == "EUR/USD" and fx["watch"]["asset_class"] == "fx"
        equity = host.call_tool(
            "alerts_watch", {"action": "add", "symbol": "AAPL", "asset_class": "equity"}
        )
        assert equity["watch"]["asset_class"] == "equity"

        listed = host.call_tool("alerts_watch", {"action": "list"})
        assert listed["count"] == 3
        assert [w["symbol"] for w in listed["watches"]] == ["BTC-USD", "EUR/USD", "AAPL"]
        assert listed["watches"][0]["rule_count"] == 0

        again = host.call_tool("alerts_watch", {"action": "add", "symbol": "BTC-USD", "label": "BTC"})
        assert again["created"] is False and again["watch"]["label"] == "BTC"

        missing = host.call_tool("alerts_watch", {"action": "add"})
        assert isinstance(missing, ToolError) and missing.details["reason"] == "invalid_arguments"
        blank = host.call_tool("alerts_watch", {"action": "add", "symbol": "   "})
        assert isinstance(blank, ToolError) and blank.details["reason"] == "invalid_arguments"
        nope = host.call_tool("alerts_watch", {"action": "remove", "symbol": "NOPE-USD"})
        assert isinstance(nope, ToolError) and nope.details["reason"] == "not_found"
        no_id = host.call_tool("alerts_watch", {"action": "remove"})
        assert isinstance(no_id, ToolError) and no_id.details["reason"] == "invalid_arguments"

        removed = host.call_tool("alerts_watch", {"action": "remove", "watch_id": watch_id})
        assert removed["removed"]["symbol"] == "BTC-USD" and removed["rules_removed"] == 0
        removed_fx = host.call_tool("alerts_watch", {"action": "remove", "symbol": "eurusd"})
        assert removed_fx["removed"]["symbol"] == "EUR/USD"
        assert host.call_tool("alerts_watch", {"action": "list"})["count"] == 1


# ── alerts_rule tool ───────────────────────────────────────────────────────────


def test_rule_tool_crud_and_validation(make_host):
    host, _ = make_host(settings={"default_cooldown_minutes": 45})
    with host:
        host.call_tool("alerts_watch", {"action": "add", "symbol": "BTC-USD"})
        host.call_tool("alerts_watch", {"action": "add", "symbol": "EUR/USD"})
        host.call_tool("alerts_watch", {"action": "add", "symbol": "AAPL"})

        assert host.call_tool("alerts_rule", {"action": "list"}) == {"rules": [], "count": 0}

        added = host.call_tool(
            "alerts_rule",
            {
                "action": "add",
                "symbol": "BTC-USD",
                "type": "rsi_below",
                "threshold": 30,
                "period": 14,
                "interval": "1d",
                "label": "oversold",
                "cooldown_minutes": 20,
                "respect_quiet_hours": False,
            },
        )
        rule = added["rule"]
        assert rule["type"] == "rsi_below" and rule["symbol"] == "BTC-USD"
        assert rule["params"] == {"threshold": 30.0, "period": 14, "interval": "1d"}
        assert rule["cooldown_minutes"] == 20 and rule["cooldown_explicit"] is True
        assert rule["respect_quiet_hours"] is False
        assert rule["condition"] == "RSI(14, 1d) <= 30"
        rule_id = rule["id"]

        defaulted = host.call_tool(
            "alerts_rule",
            {"action": "add", "symbol": "BTC-USD", "type": "price_above", "threshold": 49000},
        )["rule"]
        assert defaulted["cooldown_minutes"] == 45 and defaulted["cooldown_explicit"] is False

        sma = host.call_tool(
            "alerts_rule",
            {
                "action": "add",
                "symbol": "BTC-USD",
                "type": "sma_cross",
                "fast": 50,
                "slow": 200,
                "direction": "death",
                "interval": "1h",
            },
        )["rule"]
        assert sma["params"] == {"fast": 50, "slow": 200, "direction": "death", "interval": "1h"}
        assert "crosses below" in sma["condition"] and "death cross" in sma["condition"]

        volume = host.call_tool(
            "alerts_rule",
            {"action": "add", "symbol": "BTC-USD", "type": "volume_spike", "multiplier": 3.5, "avg_period": 10},
        )["rule"]
        assert volume["params"] == {"multiplier": 3.5, "avg_period": 10}
        hi52 = host.call_tool(
            "alerts_rule", {"action": "add", "symbol": "AAPL", "type": "high_52w"}
        )["rule"]
        assert hi52["params"] == {"lookback_days": 365}
        spread = host.call_tool(
            "alerts_rule", {"action": "add", "symbol": "BTC-USD", "type": "spread_above", "threshold": 0.25}
        )["rule"]
        assert spread["params"] == {"threshold": 0.25}
        fx_rule = host.call_tool(
            "alerts_rule", {"action": "add", "symbol": "EUR/USD", "type": "price_below", "threshold": 1.0}
        )["rule"]
        assert fx_rule["symbol"] == "EUR/USD"

        listed = host.call_tool("alerts_rule", {"action": "list", "symbol": "BTC-USD"})
        assert listed["count"] == 5
        assert all(item["symbol"] == "BTC-USD" for item in listed["rules"])
        all_rules = host.call_tool("alerts_rule", {"action": "list"})
        assert all_rules["count"] == 7

        updated = host.call_tool(
            "alerts_rule",
            {
                "action": "update",
                "rule_id": rule_id,
                "threshold": 25,
                "period": 21,
                "label": "very oversold",
                "cooldown_minutes": 5,
                "enabled": False,
            },
        )["rule"]
        assert updated["params"] == {"threshold": 25.0, "period": 21, "interval": "1d"}
        assert updated["label"] == "very oversold"
        assert updated["cooldown_minutes"] == 5 and updated["enabled"] is False

        # Validation failures map to ToolError(invalid_arguments).
        cases = [
            {"action": "add", "symbol": "BTC-USD", "type": "price_above"},
            {"action": "add", "symbol": "BTC-USD", "type": "price_above", "threshold": -1},
            {"action": "add", "symbol": "BTC-USD", "type": "sma_cross", "fast": 200, "slow": 50},
            {"action": "add", "symbol": "BTC-USD", "type": "sma_cross", "threshold": 5},
            {"action": "add", "symbol": "BTC-USD", "type": "rsi_below", "threshold": 30, "period": 1},
            {"action": "add", "symbol": "EUR/USD", "type": "rsi_below", "threshold": 30},
            {"action": "add", "symbol": "EUR/USD", "type": "pct_change_above", "threshold": 1},
            {"action": "add", "symbol": "AAPL", "type": "spread_above", "threshold": 0.1},
            {"action": "add", "symbol": "BTC-USD", "type": "volume_spike", "interval": "1h"},
            {"action": "add", "symbol": "BTC-USD"},
            {"action": "add", "type": "price_above", "threshold": 1},
            {"action": "update", "rule_id": rule_id},
            {"action": "remove"},
            {"action": "update", "rule_id": 999, "threshold": 5},
            {"action": "add", "symbol": "NOPE", "type": "price_above", "threshold": 1},
        ]
        for payload in cases:
            result = host.call_tool("alerts_rule", payload)
            assert isinstance(result, ToolError), (payload, result)
            assert result.details["reason"] in ("invalid_arguments", "not_found")

        removed = host.call_tool("alerts_rule", {"action": "remove", "rule_id": rule_id})
        assert removed["removed"]["id"] == rule_id
        again = host.call_tool("alerts_rule", {"action": "remove", "rule_id": rule_id})
        assert isinstance(again, ToolError) and again.details["reason"] == "not_found"


# ── alerts_check / alerts_history tools ────────────────────────────────────────


def test_check_tool_flow_and_dedupe(make_host):
    host, http = make_host(routes=[coinbase_ticker_route(), kraken_ticker_route()])
    with host:
        rule_id = setup_crypto(host)
        result = host.call_tool("alerts_check", {})
        assert result["watches_checked"] == 1 and result["rules_checked"] == 1
        assert result["rules_evaluated"] == 1 and result["alerts_count"] == 1
        alert = result["alerts"][0]
        assert alert["type"] == "triggered" and alert["rule_id"] == rule_id
        assert "BTC breakout (BTC-USD)" in alert["message"]
        assert "coinbase, realtime" in alert["note"]
        assert result["text"].startswith("Market alerts: 1 alert(s)")
        assert result["delivery"]["pushed"] is False
        assert result["triggered"][0]["alert_emitted"] is True
        assert result["dedupe"][0]["state"] == "triggered"
        assert result["quiet_hours"]["active"] is False
        assert result["errors"] == [] and result["skipped"] == []
        assert http.count(COINBASE_TICKER) == 1

        second = host.call_tool("alerts_check", {})
        assert second["alerts_count"] == 0 and second["text"] == ""
        assert second["suppressed"][0]["reason"] == "cooldown"
        assert second["dedupe"][0]["last_alert_at"] == "2026-12-31T20:46:30Z"

        history = host.call_tool("alerts_history", {})
        assert history["count"] == 1
        entry = history["alerts"][0]
        assert entry["type"] == "triggered" and entry["symbol"] == "BTC-USD"
        assert entry["rule_id"] == rule_id and entry["deferred"] is False
        assert "does not push notifications" in history["note"]
        assert host.call_tool("alerts_history", {"limit": 5, "type": "resolved"})["count"] == 0
        invalid = host.call_tool("alerts_history", {"limit": 0})
        assert isinstance(invalid, ToolError) and invalid.details["reason"] == "invalid_arguments"


def test_check_tool_symbol_filter_and_per_symbol_errors(make_host):
    host, http = make_host(
        routes=[
            ("GET", COINBASE_TICKER, json_response({"message": "down"})),
            ("GET", "api.frankfurter.dev", json_response(fixture_json("frankfurter_latest_eur_usd.json"))),
        ]
    )
    with host:
        host.call_tool("alerts_watch", {"action": "add", "symbol": "EUR/USD"})
        host.call_tool("alerts_rule", {"action": "add", "symbol": "EUR/USD", "type": "price_above", "threshold": 1.05})
        host.call_tool("alerts_watch", {"action": "add", "symbol": "BTC-USD"})
        host.call_tool("alerts_rule", {"action": "add", "symbol": "BTC-USD", "type": "price_above", "threshold": 1})

        only_eur = host.call_tool("alerts_check", {"symbol": "EUR/USD"})
        assert only_eur["watches_checked"] == 1 and only_eur["alerts_count"] == 1
        assert only_eur["filter"] == {"symbol": "EUR/USD"}
        assert only_eur["errors"] == []
        assert http.count("coinbase") == 0

        both = host.call_tool("alerts_check", {})
        assert both["rules_checked"] == 2 and both["rules_evaluated"] == 1
        # EUR rule is still inside cooldown from the previous check; BTC failed to fetch.
        assert both["alerts_count"] == 0
        assert both["suppressed"][0]["reason"] == "cooldown"
        btc_errors = [e for e in both["errors"] if e["symbol"] == "BTC-USD"]
        assert btc_errors and "coinbase" in btc_errors[0]["error"]
        # Coinbase returned an error payload with HTTP 200 -> provider error, then Kraken has no route.
        assert any(item["symbol"] == "BTC-USD" for item in both["skipped"])

        missing = host.call_tool("alerts_check", {"symbol": "NOPE"})
        assert isinstance(missing, ToolError) and missing.details["reason"] == "not_found"


def test_check_tool_quiet_hours_and_schedule_cli(make_host, clock):
    host, _ = make_host(
        routes=[coinbase_ticker_route(), kraken_ticker_route()],
        settings={"quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "timezone": "UTC"},
    )
    with host:
        setup_crypto(host)
        clock.set(CLOCK + 3 * 3600)  # 23:46 UTC
        night = host.call_tool("alerts_check", {})
        assert night["quiet_hours"]["active"] is True
        assert night["alerts_count"] == 0 and night["text"] == ""
        assert night["suppressed"][0]["reason"] == "quiet_hours"
        assert night["dedupe"][0]["state"] == "pending"

        clock.set(CLOCK + 11 * 3600)  # 07:46 UTC next day
        morning = host.call_tool("alerts_check", {})
        assert morning["quiet_hours"]["active"] is False
        assert morning["alerts_count"] == 1 and morning["alerts"][0]["deferred"] is True
        assert "held during quiet hours" in morning["text"]


def test_check_tool_indicator_flow_with_fixture(make_host):
    host, _ = make_host(
        routes=[
            coinbase_ticker_route(),
            coinbase_candles_route("synthetic_coinbase_candles_rsi_low.json"),
            kraken_ticker_route(),
        ]
    )
    with host:
        host.call_tool("alerts_watch", {"action": "add", "symbol": "BTC-USD"})
        host.call_tool(
            "alerts_rule",
            {"action": "add", "symbol": "BTC-USD", "type": "rsi_below", "threshold": 30},
        )
        result = host.call_tool("alerts_check", {})
        assert result["alerts_count"] == 1
        alert = result["alerts"][0]
        assert alert["rule_type"] == "rsi_below" and "RSI(14, 1d)" in alert["note"]
        history = host.call_tool("alerts_history", {"symbol": "btc", "type": "triggered"})
        assert history["count"] == 1
        assert "RSI(14, 1d)" in history["alerts"][0]["note"]


def test_policy_denial_maps_to_tool_error(make_host):
    host, _ = make_host(policy=DenyDbPolicy())
    with host:
        result = host.call_tool("alerts_watch", {"action": "list"})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "policy"
        result = host.call_tool("alerts_check", {})
        assert isinstance(result, ToolError) and result.details["reason"] == "policy"


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_root_and_watch_commands(make_host):
    host, _ = make_host()
    with host:
        root = host.run_command("alerts", [])
        text = cli_text(root)
        assert root.status == 0
        assert "eva alerts watch" in text and "eva alerts schedule" in text
        assert "never pushes notifications" in text or "never push" in text

        added = host.run_command("alerts watch", ["add", "BTC-USD", "--label", "Bitcoin"])
        assert added.status == 0
        assert "Added watch #1 BTC-USD (crypto) — Bitcoin" in added.text

        again = host.run_command("alerts watch", ["add", "btc", "--label", "BTC"])
        assert again.status == 0 and "Already watching watch #1 BTC-USD" in again.text

        fx = host.run_command("alerts watch", ["add", "EURUSD"])
        assert fx.status == 0 and "EUR/USD (fx)" in fx.text

        listed = host.run_command("alerts watch", [])
        assert listed.status == 0
        assert "[1] BTC-USD (crypto)" in listed.text and "[2] EUR/USD (fx)" in listed.text
        assert "rules 0/0 enabled" in listed.text

        usage = host.run_command("alerts watch", ["add"])
        assert usage.status == 1 and "Usage:" in usage.text

        removed = host.run_command("alerts watch", ["remove", "EURUSD"])
        assert removed.status == 0 and "Removed watch #2 EUR/USD (0 rule(s) removed)." in removed.text

        removed_id = host.run_command("alerts watch", ["remove", "--id", "1"])
        assert removed_id.status == 0 and "BTC-USD" in removed_id.text

        empty = host.run_command("alerts watch", [])
        assert empty.status == 0 and "No watches yet" in empty.text

        nope = host.run_command("alerts watch", ["remove", "NOPE"])
        assert nope.status == 1 and "alerts watch:" in nope.text

        bad_remove = host.run_command("alerts watch", ["remove"])
        assert bad_remove.status == 1 and "Usage:" in bad_remove.text


def test_cli_rule_commands(make_host):
    host, _ = make_host(settings={"default_cooldown_minutes": 30})
    with host:
        host.run_command("alerts watch", ["add", "BTC-USD"])
        host.run_command("alerts watch", ["add", "EUR/USD"])
        host.run_command("alerts watch", ["add", "AAPL"])

        empty = host.run_command("alerts rule", [])
        assert empty.status == 0 and "No rules yet" in empty.text

        added = host.run_command(
            "alerts rule",
            [
                "add", "--symbol", "BTC-USD", "--type", "price_above", "--threshold", "49000",
                "--label", "breakout", "--cooldown-minutes", "20", "--ignore-quiet-hours",
            ],
        )
        assert added.status == 0, added.text
        assert "Added rule [1] BTC-USD (crypto)  price_above  price >= 49,000" in added.text
        assert 'label "breakout"' in added.text
        assert "cooldown 20m" in added.text and "ignores quiet hours" in added.text

        defaulted = host.run_command(
            "alerts rule",
            ["add", "--symbol", "BTC-USD", "--type", "sma_cross", "--fast", "3", "--slow", "8", "--direction", "golden"],
        )
        assert defaulted.status == 0, defaulted.text
        assert "SMA(3) crosses above SMA(8) on 1d (golden cross)" in defaulted.text
        assert "cooldown 30m (default)" in defaulted.text

        listed = host.run_command("alerts rule", ["--symbol", "BTC-USD"])
        assert listed.status == 0 and "2 rule(s):" in listed.text
        assert "[2] BTC-USD (crypto)  sma_cross" in listed.text

        updated = host.run_command(
            "alerts rule", ["update", "--id", "1", "--threshold", "50000", "--disable", "--respect-quiet-hours"]
        )
        assert updated.status == 0, updated.text
        assert "Updated rule [1]" in updated.text and "price >= 50,000" in updated.text
        assert "disabled" in updated.text and "respects quiet hours" in updated.text

        no_fields = host.run_command("alerts rule", ["update", "--id", "1"])
        assert no_fields.status == 1 and "at least one field" in no_fields.text

        both_flags = host.run_command("alerts rule", ["update", "--id", "1", "--enable", "--disable"])
        assert both_flags.status == 1 and "Use either" in both_flags.text

        usage = host.run_command("alerts rule", ["add", "--symbol", "BTC-USD"])
        assert usage.status == 1 and "Usage:" in usage.text

        need_watch = host.run_command("alerts rule", ["add", "--type", "price_above", "--threshold", "1"])
        assert need_watch.status == 1 and "--watch-id" in need_watch.text

        bad = host.run_command(
            "alerts rule", ["add", "--symbol", "EUR/USD", "--type", "rsi_below", "--threshold", "30"]
        )
        assert bad.status == 1 and "alerts rule:" in bad.text and "FX watches" in bad.text

        removed = host.run_command("alerts rule", ["remove", "--id", "2"])
        assert removed.status == 0 and "Removed rule [2]" in removed.text
        missing = host.run_command("alerts rule", ["remove", "--id", "2"])
        assert missing.status == 1 and "not found" in missing.text
        usage_remove = host.run_command("alerts rule", ["remove"])
        assert usage_remove.status == 1 and "Usage:" in usage_remove.text


def test_cli_check_and_history(make_host):
    host, http = make_host(routes=[coinbase_ticker_route(), kraken_ticker_route()])
    with host:
        host.run_command("alerts watch", ["add", "BTC-USD", "--label", "Bitcoin"])
        host.run_command(
            "alerts rule", ["add", "--symbol", "BTC-USD", "--type", "price_above", "--threshold", "49000"]
        )

        check = host.run_command("alerts check", [])
        assert check.status == 0
        assert "1 enabled rule(s) on 1 watch(es); 1 evaluated, 1 alert(s)." in check.text
        assert "Market alerts: 1 alert(s) (1 triggered, 0 resolved)" in check.text
        assert "- [TRIGGERED]" in check.text

        text_only = host.run_command("alerts check", ["--text"])
        assert text_only.status == 0
        assert text_only.text == "Market alerts: no alerts."

        history = host.run_command("alerts history", [])
        assert history.status == 0
        assert "1 alert(s)" in history.text and "[TRIGGERED]" in history.text
        assert "not a delivery receipt" in history.text

        filtered = host.run_command("alerts history", ["--limit", "5", "--symbol", "BTC-USD", "--type", "triggered"])
        assert filtered.status == 0 and "1 alert(s)" in filtered.text
        empty = host.run_command("alerts history", ["--type", "resolved"])
        assert empty.status == 0 and "No alerts logged yet" in empty.text

        bad = host.run_command("alerts history", ["--limit", "0"])
        assert bad.status == 1 and "alerts history:" in bad.text

        # All providers down: `check --text` exits 1 so cron can notice the failure.
        http.routes[:] = []
        failed = host.run_command("alerts check", ["--text"])
        assert failed.status == 1
        assert failed.text.startswith("Market alerts: no alerts.")
        assert "Check errors:" in failed.text and "BTC-USD" in failed.text


def test_cli_schedule_prints_recommended_job(make_host):
    host, _ = make_host(settings={"deliver": "telegram"})
    with host:
        result = host.run_command("alerts schedule", [])
        assert result.status == 0
        text = result.text
        assert "Recommended Eva cron job for market-alerts:" in text
        assert "name:     market-alerts-check" in text
        assert "schedule: 15m (every 15 minute(s))" in text
        assert "deliver:  telegram" in text
        assert "alerts_check tool" in text and "[SILENT]" in text
        assert "eva cron create 15m" in text
        assert "--name market-alerts-check --deliver telegram --no-wrap-response" in text
        assert "Nothing is scheduled by printing this." in text
        assert "plugin itself never pushes a notification" in text

        custom = host.run_command("alerts schedule", ["--minutes", "30", "--deliver", "discord"])
        assert custom.status == 0
        assert "schedule: 30m (every 30 minute(s))" in custom.text
        assert "--deliver discord" in custom.text

        bad = host.run_command("alerts schedule", ["--minutes", "0"])
        assert bad.status == 1 and "alerts schedule:" in bad.text

        no_deliver = host.run_command("alerts schedule", ["--deliver", "local"])
        assert "--deliver local" in no_deliver.text


def test_only_the_plugin_database_file_is_written(make_host):
    host, _ = make_host(routes=[coinbase_ticker_route(), kraken_ticker_route()])
    with host:
        setup_crypto(host)
        host.call_tool("alerts_check", {})
        data_dir = Path(host.services.data_dir)
        files = sorted(path.name for path in data_dir.iterdir())
        assert files == ["market-alerts.sqlite3"]
