"""Offline SDK TestHost suite for defi-yields tools, polling and CLI (no network)."""

from __future__ import annotations

import time

import pytest

from conftest import FakeCron, FakeHttp, make_host

from hermes_sdk import CronJob, ToolError
from hermes_sdk.tools import ArgumentError

LIDO_POOL = "747c1d2a-c668-4682-b9f9-296708a3dd90"
UNISWAP_POOL = "49717ee2-9808-4288-b76d-e658195b7979"
BASE_CBBTC_POOL = "89bc7c4c-d71c-435c-ab28-56c803d51320"

POOL_KEYS = {
    "pool",
    "chain",
    "project",
    "symbol",
    "pool_meta",
    "tvl_usd",
    "apy",
    "apy_base",
    "apy_reward",
    "apy_mean_30d",
    "apy_pct_7d",
    "stablecoin",
    "il_risk",
    "exposure",
    "outlier",
    "predicted_class",
}


# ── defi_yields tool ───────────────────────────────────────────────────────────


def test_defi_yields_tool_filters_sorts_and_caches(plugin_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        out = host.call_tool(
            "defi_yields",
            {
                "chain": "Ethereum",
                "stablecoin_only": True,
                "min_tvl": 100_000_000,
                "sort": "apy",
                "limit": 5,
            },
        )
        assert out["count"] == 7 and out["returned"] == 5
        apys = [pool["apy"] for pool in out["pools"]]
        assert apys == sorted(apys, reverse=True)
        assert apys[0] == pytest.approx(5.78268)
        assert all(pool["chain"] == "Ethereum" and pool["stablecoin"] for pool in out["pools"])
        assert all(pool["tvl_usd"] >= 100_000_000 for pool in out["pools"])
        assert all(set(pool) == POOL_KEYS for pool in out["pools"])
        assert out["filters"]["chain"] == "Ethereum"
        assert out["filters"]["stablecoin_only"] is True
        assert out["filters"]["include_outliers"] is False
        assert out["source"].startswith("DeFiLlama yields")
        assert out["fetched_at"].endswith("Z")
        assert out["stale"] is False
        # one HEAD + one GET for pools; the second call is served from the SQLite cache
        assert len(http.heads("yields.llama.fi/pools")) == 1
        assert len(http.gets("yields.llama.fi/pools")) == 1
        calls_before = len(http.calls)
        again = host.call_tool("defi_yields", {"chain": "Base"})
        assert again["count"] == 1 and again["pools"][0]["project"] == "aave-v3"
        assert len(http.calls) == calls_before
        assert again["fetched_at"] == out["fetched_at"]


def test_defi_yields_tool_validation_and_outliers(plugin_module):
    host = make_host(plugin_module)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("defi_yields", {"sort": "bogus"})
        err = host.call_tool("defi_yields", {"min_apy": 8.0, "max_apy": 2.0})
        assert isinstance(err, ToolError) and "min_apy cannot be greater" in err.message
        empty = host.call_tool("defi_yields", {"min_tvl": 1e15})
        assert empty["count"] == 0 and empty["pools"] == []
        outliers = host.call_tool(
            "defi_yields", {"include_outliers": True, "sort": "apy", "limit": 1}
        )
        assert outliers["pools"][0]["project"] == "dedust"
        assert outliers["pools"][0]["outlier"] is True
        normal = host.call_tool("defi_yields", {"sort": "apy", "limit": 1})
        assert normal["pools"][0]["project"] == "uniswap-v3"
        assert normal["pools"][0]["apy"] == pytest.approx(31.07875)


def test_defi_yields_failures_and_stale_cache_fallback(plugin_module, store_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        first = host.call_tool("defi_yields", {"limit": 1})
        assert first["stale"] is False and first["count"] == 16
        # expire the cache row, then make the refresh fail: stale data is returned and flagged
        with store_module.open_db(host.services.data_dir) as conn:
            cached = store_module.cache_get(conn, "pools")
            store_module.cache_set(conn, "pools", cached["url"], 0.0, cached["body"])
        http.fail("yields.llama.fi/pools", "The request failed (ConnectError)")
        stale = host.call_tool("defi_yields", {"limit": 1})
        assert stale["stale"] is True
        assert stale["count"] == 16
        assert stale["fetched_at"].startswith("1970-01-01")
    # no cache at all: the error is surfaced as a ToolError
    http2 = FakeHttp()
    http2.fail("yields.llama.fi/pools", "The request failed (ConnectError)")
    host2 = make_host(plugin_module, http=http2)
    with host2:
        err = host2.call_tool("defi_yields", {})
        assert isinstance(err, ToolError)
        assert "DeFiLlama request failed" in err.message
        assert "ConnectError" in err.message


def test_defi_yields_ttl_zero_refetches(plugin_module):
    http = FakeHttp()
    host = make_host(plugin_module, settings={"pools_cache_minutes": 0}, http=http)
    with host:
        host.call_tool("defi_yields", {"limit": 1})
        host.call_tool("defi_yields", {"limit": 1})
        assert len(http.gets("yields.llama.fi/pools")) == 2
        assert len(http.heads("yields.llama.fi/pools")) == 2
        # enabling the cache reuses the row written by the last fetch
        host.services.settings.set("pools_cache_minutes", 10)
        host.call_tool("defi_yields", {"limit": 1})
        assert len(http.gets("yields.llama.fi/pools")) == 2


# ── defi_protocols tool ────────────────────────────────────────────────────────


def test_defi_protocols_list_and_history_tools(plugin_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        listed = host.call_tool(
            "defi_protocols", {"chain": "Base", "category": "Lending", "sort": "tvl", "limit": 5}
        )
        assert listed["count"] == 3 and listed["returned"] == 3
        names = [row["protocol"] for row in listed["protocols"]]
        assert names == ["aave-v3", "morpho-blue", "compound-v3"]
        assert all("Base" in row["chains"] for row in listed["protocols"])
        assert listed["filters"]["category"] == "Lending"
        assert listed["source"].startswith("DeFiLlama protocols")
        assert listed["fetched_at"].endswith("Z") and listed["stale"] is False

        history = host.call_tool(
            "defi_protocols", {"action": "history", "protocol": "uniswap-v3", "days": 30}
        )
        assert history["protocol"] == "uniswap-v3"
        assert history["name"] == "Uniswap V3" and history["category"] == "Dexs"
        assert history["current_tvl_usd"] == pytest.approx(1141304190)
        assert history["days"] == 30
        assert 1 <= len(history["points"]) <= 31
        assert history["point_count"] == len(history["points"])
        assert set(history["change_pct"]) == {"1d", "7d", "30d", "90d"}
        assert history["chain_tvls"][0]["chain"] == "Ethereum"
        assert history["stale"] is False and history["fetched_at"].endswith("Z")

        calls_before = len(http.calls)
        longer = host.call_tool(
            "defi_protocols", {"action": "history", "protocol": "uniswap-v3", "days": 90}
        )
        assert len(longer["points"]) > len(history["points"])
        assert len(http.calls) == calls_before  # the raw history is cached across windows

        assert isinstance(
            host.call_tool("defi_protocols", {"action": "history"}), ToolError
        )
        bad = host.call_tool("defi_protocols", {"action": "history", "protocol": "../etc"})
        assert isinstance(bad, ToolError) and "slug" in bad.message
        with pytest.raises(ArgumentError):
            host.call_tool("defi_protocols", {"action": "explode"})
        with pytest.raises(ArgumentError):
            host.call_tool("defi_protocols", {"sort": "bogus"})


def test_defi_protocol_history_oversized_payload_is_reported_honestly(plugin_module):
    http = FakeHttp()
    http.set_route(
        "api.llama.fi/protocol/aave",
        # what the host HTTP service raises when a response exceeds its 10 MiB cap
        __import__("hermes_sdk").HttpError(
            "Response body exceeds the 10485760-byte limit (11474669 bytes declared)",
            "refused",
        ),
    )
    host = make_host(plugin_module, http=http)
    with host:
        out = host.call_tool("defi_protocols", {"action": "history", "protocol": "aave"})
        assert isinstance(out, ToolError)
        assert "Could not load TVL history for 'aave'" in out.message
        assert "10485760-byte limit" in out.message


# ── defi_stablecoins tool ──────────────────────────────────────────────────────


def test_defi_stablecoins_tool(plugin_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        out = host.call_tool("defi_stablecoins", {"limit": 5})
        assert out["count"] == 14 and out["returned"] == 5
        usdt = out["stablecoins"][0]
        assert usdt["symbol"] == "USDT"
        assert usdt["peg_deviation_pct"] == pytest.approx(-0.12)
        assert usdt["flows"]["day"]["abs"] == pytest.approx(-18034596.14517212)
        assert out["filters"]["peg_type"] == "peggedUSD"
        assert out["notes"] and "peggedUSD" in out["notes"][0]
        assert out["source"].startswith("DeFiLlama stablecoins")
        assert out["fetched_at"].endswith("Z") and out["stale"] is False

        eurc = host.call_tool(
            "defi_stablecoins", {"peg_type": "all", "symbol": "EURC"}
        )
        assert eurc["count"] == 1
        row = eurc["stablecoins"][0]
        assert row["peg_type"] == "peggedEUR"
        assert row["peg_deviation_pct"] is None
        assert "non-USD peg" in row["deviation_note"]

        depegged = host.call_tool("defi_stablecoins", {"sort": "deviation", "limit": 2})
        assert [row["symbol"] for row in depegged["stablecoins"]] == ["USTC", "DEUSD"]
        assert depegged["stablecoins"][0]["peg_deviation_pct"] == pytest.approx(-100.0)

        # cached: no second GET for stablecoins
        calls_before = len(http.calls)
        host.call_tool("defi_stablecoins", {"sort": "flow_1d", "limit": 1})
        assert len(http.calls) == calls_before
        with pytest.raises(ArgumentError):
            host.call_tool("defi_stablecoins", {"sort": "bogus"})


# ── defi_watch tool ────────────────────────────────────────────────────────────


def test_defi_watch_apy_lifecycle_and_validation(plugin_module):
    host = make_host(plugin_module)
    with host:
        empty = host.call_tool("defi_watch", {})
        assert empty["watches"] == [] and empty["count"] == 0
        assert empty["settings"]["alert_cooldown_minutes"] == 360
        assert empty["settings"]["repeat_alerts"] is False
        assert empty["settings"]["default_peg_threshold_pct"] == pytest.approx(1.0)

        assert isinstance(
            host.call_tool("defi_watch", {"action": "add", "kind": "apy", "pool": LIDO_POOL}),
            ToolError,
        )
        both = host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": LIDO_POOL, "min_apy": 8.0, "max_apy": 2.0},
        )
        assert isinstance(both, ToolError) and "cannot be greater" in both.message
        wrong_field = host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": LIDO_POOL, "min_apy": 2.0, "max_deviation_pct": 1.0},
        )
        assert isinstance(wrong_field, ToolError) and "peg watches only" in wrong_field.message

        added = host.call_tool(
            "defi_watch",
            {
                "action": "add",
                "kind": "apy",
                "pool": LIDO_POOL,
                "min_apy": 2.0,
                "max_apy": 5.0,
                "label": "Lido",
                "cooldown_minutes": 90,
            },
        )
        watch = added["watch"]
        assert added["action"] == "add"
        assert watch["id"] == 1 and watch["kind"] == "apy"
        assert watch["target"] == LIDO_POOL and watch["label"] == "Lido"
        assert watch["min_apy"] == 2.0 and watch["max_apy"] == 5.0
        assert watch["cooldown_minutes"] == 90
        assert watch["state"] == "ok" and watch["enabled"] is True
        assert watch["last_value"] is None and watch["last_alert_at"] is None

        dup = host.call_tool(
            "defi_watch", {"action": "add", "kind": "apy", "pool": LIDO_POOL, "min_apy": 1.0}
        )
        assert isinstance(dup, ToolError) and "already exists (watch_id 1)" in dup.message

        listed = host.call_tool("defi_watch", {"action": "list"})
        assert listed["count"] == 1 and listed["watches"][0]["id"] == 1

        updated = host.call_tool(
            "defi_watch", {"action": "settings", "watch_id": 1, "min_apy": 3.0, "label": "Lido ETH"}
        )
        assert updated["watch"]["min_apy"] == 3.0 and updated["watch"]["max_apy"] == 5.0
        assert updated["watch"]["label"] == "Lido ETH"

        no_changes = host.call_tool("defi_watch", {"action": "settings", "watch_id": 1})
        assert isinstance(no_changes, ToolError) and "Nothing to update" in no_changes.message
        wrong_kind = host.call_tool(
            "defi_watch", {"action": "settings", "watch_id": 1, "max_deviation_pct": 1.0}
        )
        assert isinstance(wrong_kind, ToolError) and "peg watches only" in wrong_kind.message
        bad_id = host.call_tool(
            "defi_watch", {"action": "settings", "watch_id": 99, "label": "x"}
        )
        assert isinstance(bad_id, ToolError) and "No watch with id 99" in bad_id.message
        no_id = host.call_tool("defi_watch", {"action": "settings", "label": "x"})
        assert isinstance(no_id, ToolError) and "needs watch_id" in no_id.message

        removed = host.call_tool("defi_watch", {"action": "remove", "watch_id": 1})
        assert removed["removed"]["id"] == 1
        missing = host.call_tool("defi_watch", {"action": "remove", "watch_id": 1})
        assert isinstance(missing, ToolError) and "No watch with id 1" in missing.message
        with pytest.raises(ArgumentError):
            host.call_tool("defi_watch", {"action": "explode"})


def test_defi_watch_peg_add_resolves_symbols_and_rejects_non_usd(plugin_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        eurc = host.call_tool("defi_watch", {"action": "add", "kind": "peg", "stablecoin": "EURC"})
        assert isinstance(eurc, ToolError)
        assert "peggedUSD" in eurc.message and "peggedEUR" in eurc.message

        unknown = host.call_tool("defi_watch", {"action": "add", "kind": "peg", "stablecoin": "NOPE"})
        assert isinstance(unknown, ToolError) and "No stablecoin symbol matches" in unknown.message

        ambiguous = host.call_tool("defi_watch", {"action": "add", "kind": "peg", "stablecoin": "USDE"})
        assert isinstance(ambiguous, ToolError) and "ambiguous" in ambiguous.message
        assert "id 146" in ambiguous.message and "id 264" in ambiguous.message

        bad_threshold = host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "peg", "stablecoin": "USDT", "max_deviation_pct": 0},
        )
        assert isinstance(bad_threshold, ToolError) and "between 0.01 and 100" in bad_threshold.message

        added = host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "peg", "stablecoin": "USDT", "max_deviation_pct": 0.5},
        )
        watch = added["watch"]
        assert watch["kind"] == "peg" and watch["target"] == "1"
        assert watch["label"] == "Tether (USDT)"
        assert watch["max_deviation_pct"] == 0.5 and watch["min_apy"] is None

        by_id = host.call_tool(
            "defi_watch", {"action": "add", "kind": "peg", "stablecoin": "2"}
        )
        assert by_id["watch"]["target"] == "2"
        assert by_id["watch"]["label"] == "USD Coin (USDC)"
        assert by_id["watch"]["max_deviation_pct"] == pytest.approx(1.0)  # default threshold

        apy = host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": UNISWAP_POOL, "min_apy": 10.0},
        )
        assert apy["watch"]["id"] == 3

        # remove by target: peg by symbol resolves to its stored numeric id
        removed_peg = host.call_tool(
            "defi_watch", {"action": "remove", "kind": "peg", "stablecoin": "USDT"}
        )
        assert removed_peg["removed"]["id"] == 1
        removed_apy = host.call_tool(
            "defi_watch", {"action": "remove", "kind": "apy", "pool": UNISWAP_POOL}
        )
        assert removed_apy["removed"]["id"] == 3
        assert host.call_tool("defi_watch", {})["count"] == 1
        # removing an unknown target is a clear error
        gone = host.call_tool(
            "defi_watch", {"action": "remove", "kind": "apy", "pool": UNISWAP_POOL}
        )
        assert isinstance(gone, ToolError) and "No apy watch matches" in gone.message
        # stablecoins data was fetched once and then served from cache for the second add
        assert len(http.gets("stablecoins.llama.fi/stablecoins")) == 1


# ── defi_poll ──────────────────────────────────────────────────────────────────


def test_defi_poll_with_no_watches_does_not_fetch(plugin_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        out = host.call_tool("defi_poll", {"deliver_text": True})
        assert out == {
            "watches": 0,
            "checked": 0,
            "alerts": [],
            "errors": [],
            "skipped": [],
            "text": "",
        }
        assert http.calls == []


def test_defi_poll_apy_trigger_silence_and_resolve(plugin_module, store_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        host.call_tool(
            "defi_watch",
            {
                "action": "add",
                "kind": "apy",
                "pool": LIDO_POOL,
                "min_apy": 2.0,
                "label": "Lido",
            },
        )
        first = host.call_tool("defi_poll", {"deliver_text": True})
        assert first["watches"] == 1 and first["checked"] == 1
        assert first["errors"] == [] and first["skipped"] == []
        assert len(first["alerts"]) == 1
        alert = first["alerts"][0]
        assert alert["type"] == "triggered" and alert["kind"] == "apy"
        assert alert["watch_id"] == 1 and alert["target"] == LIDO_POOL
        assert alert["label"] == "Lido"
        assert alert["value"] == pytest.approx(2.53323)
        assert alert["condition"] == "APY ≥ 2.00%"
        assert "lido STETH on Ethereum" in alert["note"]
        assert "APY 2.53%" in alert["note"]
        assert alert["message"].startswith("Lido — lido STETH on Ethereum")
        assert alert["at"].endswith("Z")
        assert first["text"].startswith("DeFi watch: 1 alert(s) (1 triggered, 0 resolved)")
        assert "[TRIGGERED] APY Lido — lido STETH on Ethereum" in first["text"]
        assert "met condition: APY ≥ 2.00%" in first["text"]

        # unchanged triggered: nothing reported, empty text
        second = host.call_tool("defi_poll", {"deliver_text": True})
        assert second["alerts"] == [] and second["text"] == ""
        assert second["checked"] == 1

        # raise the threshold through settings: state resets, now untriggered, so no alert
        host.call_tool(
            "defi_watch", {"action": "settings", "watch_id": 1, "min_apy": 3.0}
        )
        third = host.call_tool("defi_poll", {})
        assert third["alerts"] == [] and "text" not in third
        watch = host.call_tool("defi_watch", {})["watches"][0]
        assert watch["state"] == "ok" and watch["last_value"] == pytest.approx(2.53323)
        assert watch["last_alert_kind"] is None

        # lower the threshold again → a fresh triggered alert
        host.call_tool(
            "defi_watch", {"action": "settings", "watch_id": 1, "min_apy": 2.0}
        )
        fourth = host.call_tool("defi_poll", {"deliver_text": True})
        assert len(fourth["alerts"]) == 1 and fourth["alerts"][0]["type"] == "triggered"

        # change the stored threshold without resetting state, so the next poll resolves it
        with store_module.open_db(host.services.data_dir) as conn:
            store_module.update_watch(conn, 1, {"min_apy": 3.0})
        fifth = host.call_tool("defi_poll", {"deliver_text": True})
        assert len(fifth["alerts"]) == 1
        resolved = fifth["alerts"][0]
        assert resolved["type"] == "resolved" and resolved["value"] == pytest.approx(2.53323)
        assert resolved["condition"] == "APY ≥ 3.00%"
        assert "no longer met condition: APY ≥ 3.00%" in resolved["message"]
        assert "[RESOLVED] APY" in fifth["text"]
        assert "(0 triggered, 1 resolved)" in fifth["text"]
        watch = host.call_tool("defi_watch", {})["watches"][0]
        assert watch["state"] == "ok" and watch["last_alert_kind"] == "resolved"

        sixth = host.call_tool("defi_poll", {"deliver_text": True})
        assert sixth["alerts"] == [] and sixth["text"] == ""


def test_defi_poll_band_multiple_watches_and_skips(plugin_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": LIDO_POOL, "min_apy": 2.0, "max_apy": 3.0},
        )
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": UNISWAP_POOL, "min_apy": 20.0},
        )
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": BASE_CBBTC_POOL, "min_apy": 5.0},
        )
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": "missing-pool-id", "min_apy": 1.0},
        )
        out = host.call_tool("defi_poll", {"deliver_text": True})
        assert out["watches"] == 4 and out["checked"] == 3
        assert out["errors"] == []
        assert len(out["alerts"]) == 2
        assert out["alerts"][0]["condition"] == "APY between 2.00% and 3.00%"
        assert out["alerts"][1]["condition"] == "APY ≥ 20.00%"
        assert out["alerts"][1]["value"] == pytest.approx(31.07875)
        assert len(out["skipped"]) == 1
        assert out["skipped"][0]["watch_id"] == 4
        assert "pool not found" in out["skipped"][0]["reason"]
        assert out["text"].startswith("DeFi watch: 2 alert(s) (2 triggered, 0 resolved)")
        assert out["text"].count("\n- [TRIGGERED] APY") == 2
        # the skipped watch keeps state ok, with its last_note explaining why
        watches = host.call_tool("defi_watch", {})["watches"]
        missing = next(w for w in watches if w["target"] == "missing-pool-id")
        assert missing["state"] == "ok" and "pool not found" in missing["last_note"]


def test_defi_poll_peg_trigger_and_resolve(plugin_module, store_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "peg", "stablecoin": "USDT", "max_deviation_pct": 0.05},
        )
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "peg", "stablecoin": "USDC", "max_deviation_pct": 1.0},
        )
        out = host.call_tool("defi_poll", {"deliver_text": True})
        assert out["checked"] == 2 and out["errors"] == []
        assert len(out["alerts"]) == 1
        alert = out["alerts"][0]
        assert alert["type"] == "triggered" and alert["kind"] == "peg"
        assert alert["watch_id"] == 1 and alert["target"] == "1"
        assert alert["value"] == pytest.approx(-0.12)
        assert alert["condition"] == "|deviation| ≥ 0.05%"
        assert "Tether (USDT)" in alert["note"]
        assert "price $0.9988" in alert["note"] and "deviation -0.12%" in alert["note"]
        assert "[TRIGGERED] PEG Tether (USDT)" in out["text"]
        assert out["text"].startswith("DeFi watch: 1 alert(s) (1 triggered, 0 resolved)")
        # USDC is within ±1.00% and stays quiet
        assert host.call_tool("defi_poll", {"deliver_text": True})["alerts"] == []

        # widen USDT's threshold without resetting state → next poll resolves the alert
        with store_module.open_db(host.services.data_dir) as conn:
            store_module.update_watch(conn, 1, {"max_deviation_pct": 5.0})
        resolved = host.call_tool("defi_poll", {"deliver_text": True})
        assert len(resolved["alerts"]) == 1
        assert resolved["alerts"][0]["type"] == "resolved"
        assert resolved["alerts"][0]["condition"] == "|deviation| ≥ 5.00%"
        assert "[RESOLVED] PEG" in resolved["text"]
        assert host.call_tool("defi_poll", {})["alerts"] == []


def test_defi_poll_repeat_alerts_cooldown_and_setting(plugin_module, store_module):
    http = FakeHttp()
    host = make_host(
        plugin_module,
        http=http,
        settings={"repeat_alerts": True, "alert_cooldown_minutes": 60},
    )
    with host:
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": LIDO_POOL, "min_apy": 2.0},
        )
        first = host.call_tool("defi_poll", {"deliver_text": True})
        assert first["alerts"][0]["type"] == "triggered"
        # a repeat inside the cooldown window is suppressed
        assert host.call_tool("defi_poll", {"deliver_text": True})["alerts"] == []
        # move last_alert_at past the cooldown → a still_triggered reminder
        with store_module.open_db(host.services.data_dir) as conn:
            store_module.update_watch(
                conn, 1, {"last_alert_at": time.time() - 61 * 60}
            )
        reminder = host.call_tool("defi_poll", {"deliver_text": True})
        assert len(reminder["alerts"]) == 1
        assert reminder["alerts"][0]["type"] == "still_triggered"
        assert "still meets condition: APY ≥ 2.00%" in reminder["alerts"][0]["message"]
        assert "[STILL TRIGGERED] APY" in reminder["text"]
        assert "(0 triggered, 0 resolved, 1 still triggered)" in reminder["text"]
        assert host.call_tool("defi_poll", {"deliver_text": True})["alerts"] == []
        # with the setting off, an elapsed cooldown still produces nothing
        host.services.settings.set("repeat_alerts", False)
        with store_module.open_db(host.services.data_dir) as conn:
            store_module.update_watch(
                conn, 1, {"last_alert_at": time.time() - 10_000}
            )
        assert host.call_tool("defi_poll", {"deliver_text": True})["alerts"] == []


def test_defi_poll_dataset_failure_reports_error_and_keeps_state(plugin_module, store_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": LIDO_POOL, "min_apy": 2.0},
        )
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "peg", "stablecoin": "USDT", "max_deviation_pct": 0.5},
        )
        # Pools: an already-triggered watch. Expire cache and fail both datasets.
        host.call_tool("defi_poll", {})
        with store_module.open_db(host.services.data_dir) as conn:
            for key in ("pools", "stablecoins"):
                cached = store_module.cache_get(conn, key)
                store_module.cache_set(conn, key, cached["url"], 0.0, cached["body"])
        http.fail("yields.llama.fi/pools", "The request failed (ConnectError)")
        http.fail("stablecoins.llama.fi/stablecoins", "The request failed (ConnectError)")
        out = host.call_tool("defi_poll", {"deliver_text": True})
        assert out["watches"] == 2 and out["checked"] == 0
        assert out["alerts"] == [] and out["text"] == ""
        datasets = {error["dataset"] for error in out["errors"]}
        assert datasets == {"pools", "stablecoins"}
        assert all("ConnectError" in error["error"] for error in out["errors"])
        # state was not changed by the failed poll
        watches = host.call_tool("defi_watch", {})["watches"]
        states = {watch["kind"]: watch["state"] for watch in watches}
        assert states == {"apy": "triggered", "peg": "ok"}  # USDT dev 0.12% < 0.5% threshold


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_parent_and_yields(plugin_module):
    host = make_host(plugin_module)
    with host:
        parent = host.run_command("defi", [])
        assert parent.status == 0
        assert "yields, tvl, stablecoins, watch, poll, schedule" in parent.text

        yields = host.run_command(
            "defi yields", ["--chain", "Ethereum", "--stable", "--sort", "apy", "--limit", "3"]
        )
        assert yields.status == 0
        assert "DeFi yield pools — 3 shown of 8 matched" in yields.text
        assert "aave-v3 USDC (Umbrella) on Ethereum" in yields.text
        assert "APY 6.02%" in yields.text
        assert "TVL $46.16M" in yields.text
        assert "pool 6f00d46b-8735-49ae-9ced-2a0fccc56ad0" in yields.text
        assert "DeFiLlama yields" in yields.text

        min_apy = host.run_command("defi yields", ["--min-apy", "5", "--stable"])
        assert min_apy.status == 0 and "4 shown of 4 matched" in min_apy.text
        bad = host.run_command("defi yields", ["--min-apy", "9", "--max-apy", "2"])
        assert bad.status == 1 and "min_apy cannot be greater" in bad.text
        empty = host.run_command("defi yields", ["--chain", "Nowhere"])
        assert empty.status == 0 and "No yield pools match those filters." in empty.text
        with_outliers = host.run_command(
            "defi yields", ["--include-outliers", "--sort", "apy", "--limit", "1"]
        )
        assert with_outliers.status == 0 and "dedust ARBUZ-UNIC" in with_outliers.text
        assert "outlier" in with_outliers.text and "[IL risk, outlier]" in with_outliers.text


def test_cli_tvl_list_history_and_errors(plugin_module):
    host = make_host(plugin_module)
    with host:
        listed = host.run_command(
            "defi tvl", ["--chain", "Base", "--category", "Lending", "--limit", "2"]
        )
        assert listed.status == 0
        assert "DeFi protocol TVL — 2 shown of 3 matched" in listed.text
        assert "Aave V3 (aave-v3)" in listed.text
        assert "Morpho Blue (morpho-blue)" in listed.text
        assert "[Lending]" in listed.text

        history = host.run_command("defi tvl", ["--protocol", "uniswap-v3", "--days", "30"])
        assert history.status == 0
        assert "Uniswap V3 (uniswap-v3) — DeFiLlama protocol TVL" in history.text
        assert "Current TVL: $1.14B" in history.text
        assert "Change: 1d" in history.text and "90d" in history.text
        assert "Chains: Ethereum $621.56M, Base $248.34M" in history.text
        assert "TVL history (last 30 day(s)" in history.text
        assert "(sampled 12 of" in history.text
        assert "api.llama.fi/protocol/{slug}" in history.text

        bad_slug = host.run_command("defi tvl", ["--protocol", "../etc"])
        assert bad_slug.status == 1 and "slug" in bad_slug.text
        empty = host.run_command("defi tvl", ["--chain", "Nowhere"])
        assert empty.status == 0 and "No protocols match those filters." in empty.text


def test_cli_stablecoins(plugin_module):
    host = make_host(plugin_module)
    with host:
        out = host.run_command("defi stablecoins", ["--limit", "3"])
        assert out.status == 0
        assert "Stablecoins (peggedUSD) — 3 shown of 14 matched" in out.text
        assert "USDT — Tether" in out.text
        assert "price $0.9988" in out.text
        assert "deviation -0.12%" in out.text
        assert "flows 1d -$18.03M (-0.01%)" in out.text
        assert "Peg deviation is measured against $1.00" in out.text

        eurc = host.run_command("defi stablecoins", ["--peg", "all", "--symbol", "EURC"])
        assert eurc.status == 0
        assert "Stablecoins (all) — 1 shown of 1 matched" in eurc.text
        assert "EURC — EURC" in eurc.text
        assert "non-USD peg" in eurc.text

        depegged = host.run_command("defi stablecoins", ["--sort", "deviation", "--limit", "1"])
        assert depegged.status == 0
        assert "USTC — TerraClassicUSD" in depegged.text
        assert "-100.00%" in depegged.text

        empty = host.run_command("defi stablecoins", ["--min-supply", "1e15"])
        assert empty.status == 0 and "No stablecoins match those filters." in empty.text


def test_cli_watch_lifecycle_and_errors(plugin_module):
    host = make_host(plugin_module)
    with host:
        empty = host.run_command("defi watch", [])
        assert empty.status == 0 and "No DeFi watches yet." in empty.text

        added = host.run_command(
            "defi watch",
            ["--add-apy", LIDO_POOL, "--min-apy", "2", "--max-apy", "5", "--label", "Lido"],
        )
        assert added.status == 0 and "Added APY watch #1." in added.text
        assert "[1] apy  pool " + LIDO_POOL in added.text
        assert "min 2.00% max 5.00%" in added.text and "state ok" in added.text
        assert 'label "Lido"' in added.text

        listed = host.run_command("defi watch", [])
        assert listed.status == 0
        assert "DeFi watch list (1):" in listed.text
        assert "Defaults: cooldown 360m, repeat_alerts false, peg threshold 1.00%" in listed.text

        updated = host.run_command("defi watch", ["--set", "1", "--min-apy", "3"])
        assert updated.status == 0 and "Updated watch #1." in updated.text
        assert "min 3.00% max 5.00%" in updated.text

        nothing = host.run_command("defi watch", ["--set", "1"])
        assert nothing.status == 1 and "--set needs at least one" in nothing.text

        peg = host.run_command(
            "defi watch", ["--add-peg", "USDT", "--max-deviation", "0.5", "--cooldown-minutes", "30"]
        )
        assert peg.status == 0 and "Added peg watch #2." in peg.text
        assert "stablecoin id 1" in peg.text and "Tether (USDT)" in peg.text
        assert "max deviation 0.50%" in peg.text and "cooldown 30m" in peg.text

        disabled = host.run_command("defi watch", ["--set", "2", "--disable"])
        assert disabled.status == 0 and "disabled" in disabled.text
        enabled = host.run_command("defi watch", ["--set", "2", "--enable"])
        assert enabled.status == 0 and "state ok" in enabled.text and "enabled" in enabled.text

        removed = host.run_command("defi watch", ["--remove", "1"])
        assert removed.status == 0 and "Removed watch #1: apy" in removed.text
        missing = host.run_command("defi watch", ["--remove", "1"])
        assert missing.status == 1 and "No watch with id 1." in missing.text

        # error cases map to status 1 with clear text
        no_bounds = host.run_command("defi watch", ["--add-apy", LIDO_POOL])
        assert no_bounds.status == 1 and "needs min_apy and/or max_apy" in no_bounds.text
        eurc = host.run_command("defi watch", ["--add-peg", "EURC"])
        assert eurc.status == 1 and "peggedUSD" in eurc.text
        two_actions = host.run_command(
            "defi watch", ["--add-apy", LIDO_POOL, "--min-apy", "1", "--remove", "2"]
        )
        assert two_actions.status == 1 and "Choose one of" in two_actions.text
        both_flags = host.run_command("defi watch", ["--set", "2", "--enable", "--disable"])
        assert both_flags.status == 1 and "either --enable or --disable" in both_flags.text


def test_cli_poll_text_and_default_output(plugin_module):
    host = make_host(plugin_module)
    with host:
        no_watches = host.run_command("defi poll", ["--text"])
        assert no_watches.status == 0 and no_watches.text == "DeFi watch: no changes."
        assert "checked 0 of 0 enabled watch(es)" in host.run_command("defi poll", []).text

        host.run_command("defi watch", ["--add-apy", LIDO_POOL, "--min-apy", "2", "--label", "Lido"])
        first = host.run_command("defi poll", ["--text"])
        assert first.status == 0
        assert first.text.startswith("DeFi watch: 1 alert(s) (1 triggered, 0 resolved)")
        assert "[TRIGGERED] APY Lido" in first.text
        assert "lido STETH on Ethereum" in first.text

        second = host.run_command("defi poll", ["--text"])
        assert second.status == 0 and second.text == "DeFi watch: no changes."

        default = host.run_command("defi poll", [])
        assert default.status == 0
        assert "DeFi watch: checked 1 of 1 enabled watch(es), 0 alert(s)." in default.text

        # trigger again through a threshold change, then inspect the default output
        host.run_command("defi watch", ["--set", "1", "--min-apy", "3"])
        host.run_command("defi watch", ["--set", "1", "--min-apy", "2"])
        shown = host.run_command("defi poll", [])
        assert shown.status == 0
        assert "checked 1 of 1 enabled watch(es), 1 alert(s)." in shown.text
        assert "[TRIGGERED] APY Lido" in shown.text


def test_cli_poll_reports_dataset_errors(plugin_module, store_module):
    http = FakeHttp()
    host = make_host(plugin_module, http=http)
    with host:
        host.call_tool(
            "defi_watch",
            {"action": "add", "kind": "apy", "pool": LIDO_POOL, "min_apy": 2.0},
        )
        host.call_tool("defi_poll", {})  # populate the cache before expiring it
        with store_module.open_db(host.services.data_dir) as conn:
            cached = store_module.cache_get(conn, "pools")
            store_module.cache_set(conn, "pools", cached["url"], 0.0, cached["body"])
        http.fail("yields.llama.fi/pools", "The request failed (ConnectError)")
        text_only = host.run_command("defi poll", ["--text"])
        assert text_only.status == 1
        assert "DeFi watch: no changes." in text_only.text
        assert "Poll errors:" in text_only.text and "pools: DeFiLlama request failed" in text_only.text
        default = host.run_command("defi poll", [])
        assert default.status == 1
        assert "checked 0 of 1 enabled watch(es), 0 alert(s)." in default.text
        assert "Poll errors:" in default.text


def test_cli_schedule_lifecycle_and_guards(plugin_module):
    cron = FakeCron()
    host = make_host(
        plugin_module, cron=cron, settings={"deliver": "telegram", "alert_cooldown_minutes": 360}
    )
    with host:
        created = host.run_command("defi schedule", ["--minutes", "30"])
        assert created.status == 0 and "every 30 minute(s)" in created.text
        assert len(cron.jobs) == 1
        call = cron.created[0]
        assert call["name"] == "defi-yields-poll"
        assert call["schedule"] == "30m"
        assert call["deliver"] == "telegram"
        assert "defi_poll" in call["prompt"] and "deliver_text=true" in call["prompt"]
        assert "DeFi watch: no changes." in call["prompt"]
        first_job = next(iter(cron.jobs))

        second = host.run_command("defi schedule", ["--minutes", "60"])
        assert second.status == 0 and len(cron.jobs) == 1
        assert cron.removed == [first_job]
        assert cron.created[1]["schedule"] == "60m"

        off = host.run_command("defi schedule", ["--off"])
        assert off.status == 0 and cron.jobs == {}
        nothing = host.run_command("defi schedule", ["--off"])
        assert "No defi-yields poll job is scheduled." in nothing.text

        bad = host.run_command("defi schedule", ["--minutes", "0"])
        assert bad.status == 1 and "between 1 and 1440" in bad.text
        bad2 = host.run_command("defi schedule", ["--minutes", "1441"])
        assert bad2.status == 1

    denied = FakeCron(fail=PermissionError("scheduled runs may not create cron jobs"))
    host2 = make_host(plugin_module, cron=denied)
    with host2:
        result = host2.run_command("defi schedule", ["--minutes", "15"])
        assert result.status == 1
        assert "cron.allow_agent_scheduling is off" in result.text

    host3 = make_host(plugin_module)  # FakeServices with no cron service
    with host3:
        result = host3.run_command("defi schedule", ["--minutes", "15"])
        assert result.status == 1
        assert "cron service did not confirm it" in result.text


def test_cli_watch_add_peg_reports_data_failure(plugin_module):
    http = FakeHttp()
    http.fail("stablecoins.llama.fi/stablecoins", "The request failed (ConnectError)")
    host = make_host(plugin_module, http=http)
    with host:
        out = host.run_command("defi watch", ["--add-peg", "USDT"])
        assert out.status == 1
        assert "DeFiLlama request failed" in out.text


def test_settings_clamped_in_list_defaults(plugin_module):
    host = make_host(
        plugin_module,
        settings={
            "alert_cooldown_minutes": -5,
            "default_peg_threshold_pct": 500,
            "repeat_alerts": "yes",
        },
    )
    with host:
        out = host.call_tool("defi_watch", {})
        assert out["settings"]["alert_cooldown_minutes"] == 0
        assert out["settings"]["default_peg_threshold_pct"] == pytest.approx(100.0)
        assert out["settings"]["repeat_alerts"] is True
        added = host.call_tool(
            "defi_watch", {"action": "add", "kind": "peg", "stablecoin": "USDT"}
        )
        assert added["watch"]["max_deviation_pct"] == pytest.approx(100.0)
        assert added["watch"]["cooldown_minutes"] == 0
