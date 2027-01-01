"""Offline tests for defillama.py: HTTP (plain + range chunks), parsing, filtering."""

from __future__ import annotations

import json

import pytest

from conftest import FakeHttp, fixture_bytes, fixture_json, fixture_text

from hermes_sdk import HttpError, HttpResponse
from hermes_sdk.testing import FakeServices


def _services(http):
    return FakeServices(http=http).to_services()


# ── HTTP: plain GET, HEAD, range chunks ────────────────────────────────────────


def test_fetch_json_plain_single_get_with_user_agent(defillama_module):
    http = FakeHttp()
    services = _services(http)
    data = defillama_module.fetch_json(services, defillama_module.POOLS_URL)
    assert len(data["data"]) == 17
    assert http.heads() == []
    gets = http.gets()
    assert len(gets) == 1
    headers = gets[0]["headers"]
    assert headers["accept"] == "application/json"
    assert headers["user-agent"].startswith("EvaDefiYields/0.1")
    assert "range" not in headers


def test_fetch_json_head_then_plain_get_when_small(defillama_module):
    http = FakeHttp()
    services = _services(http)
    data = defillama_module.fetch_json(
        services,
        defillama_module.POOLS_URL,
        allow_ranges=True,
        chunk_bytes=3000,
        max_inline=10_000_000,
    )
    assert len(data["data"]) == 17
    assert len(http.heads()) == 1
    gets = http.gets()
    assert len(gets) == 1 and "range" not in gets[0]["headers"]


def test_fetch_json_chunks_a_large_response_by_byte_range(defillama_module):
    http = FakeHttp()
    services = _services(http)
    raw = fixture_bytes("yields_pools.json")
    data = defillama_module.fetch_json(
        services,
        defillama_module.POOLS_URL,
        allow_ranges=True,
        chunk_bytes=3000,
        max_inline=5000,
    )
    assert data == json.loads(raw.decode("utf-8"))
    heads = http.heads()
    assert len(heads) == 1
    assert heads[0]["headers"]["accept-encoding"] == "identity"
    gets = http.gets()
    expected_chunks = (len(raw) + 2999) // 3000
    assert len(gets) == expected_chunks and expected_chunks > 1
    ranges = [call["headers"]["range"] for call in gets]
    assert ranges[0] == "bytes=0-2999"
    assert ranges[-1].startswith(f"bytes={(expected_chunks - 1) * 3000}-")
    assert all(call["headers"]["accept-encoding"] == "identity" for call in gets)
    # The reassembled body is byte-identical to the fixture (validated by FakeHttp's Content-Range).
    assert all("range" in call["headers"] for call in gets)


def test_fetch_json_large_response_without_range_support_fails_clearly(defillama_module):
    http = FakeHttp(serve_ranges=False)
    services = _services(http)
    with pytest.raises(defillama_module.FetchError) as info:
        defillama_module.fetch_json(
            services,
            defillama_module.POOLS_URL,
            allow_ranges=True,
            chunk_bytes=3000,
            max_inline=5000,
        )
    message = str(info.value)
    assert "does not support byte ranges" in message
    assert "MiB" in message
    assert http.gets() == []  # never attempted a plain GET that the host would refuse


def test_fetch_json_range_ignored_fails_clearly(defillama_module):
    http = FakeHttp()
    http.advertise_ranges = True
    http.honour_ranges = False  # HEAD promises ranges, GET returns 200 with the whole body
    services = _services(http)
    with pytest.raises(defillama_module.FetchError) as info:
        defillama_module.fetch_json(
            services,
            defillama_module.POOLS_URL,
            allow_ranges=True,
            chunk_bytes=3000,
            max_inline=5000,
        )
    assert "ignored the byte-range request" in str(info.value)


def test_fetch_json_etag_change_between_chunks_fails(defillama_module):
    http = FakeHttp()
    http.etags = ['"v1"', '"v1"', '"v2"', '"v2"', '"v2"', '"v2"']
    services = _services(http)
    with pytest.raises(defillama_module.FetchError) as info:
        defillama_module.fetch_json(
            services,
            defillama_module.POOLS_URL,
            allow_ranges=True,
            chunk_bytes=3000,
            max_inline=5000,
        )
    assert "changed while it was being downloaded" in str(info.value)


def test_fetch_json_host_http_error_maps_to_fetch_error(defillama_module):
    http = FakeHttp()
    http.fail("yields.llama.fi/pools", "Response body exceeds the 10485760-byte limit")
    services = _services(http)
    with pytest.raises(defillama_module.FetchError) as info:
        defillama_module.fetch_json(services, defillama_module.POOLS_URL)
    assert "DeFiLlama request failed" in str(info.value)
    assert "10485760-byte limit" in str(info.value)


class _StatusHttp(FakeHttp):
    def __init__(self, status):
        super().__init__()
        self.status = status

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        if method.upper() == "HEAD":
            return super().request(method, url, headers=headers, timeout=timeout)
        self.calls.append({"method": method.upper(), "url": url, "headers": dict(headers or {}), "timeout": timeout})
        return HttpResponse(self.status, {"content-type": "text/plain"}, b"upstream error")


def test_fetch_json_non_200_fails(defillama_module):
    services = _services(_StatusHttp(503))
    with pytest.raises(defillama_module.FetchError) as info:
        defillama_module.fetch_json(services, defillama_module.POOLS_URL)
    assert "HTTP 503" in str(info.value)


def test_fetch_json_invalid_json_fails(defillama_module):
    http = FakeHttp([("yields.llama.fi/pools", b"<html>not json</html>")])
    services = _services(http)
    with pytest.raises(defillama_module.FetchError) as info:
        defillama_module.fetch_json(services, defillama_module.POOLS_URL)
    assert "invalid JSON" in str(info.value)


# ── yields pools ───────────────────────────────────────────────────────────────


def test_parse_pools_normalises_real_fixture(defillama_module):
    pools = defillama_module.parse_pools(fixture_json("yields_pools.json"))
    assert len(pools) == 17
    keys = {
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
    assert all(set(pool) == keys for pool in pools)
    lido = next(pool for pool in pools if pool["pool"] == "747c1d2a-c668-4682-b9f9-296708a3dd90")
    assert lido["chain"] == "Ethereum"
    assert lido["project"] == "lido"
    assert lido["symbol"] == "STETH"
    assert lido["tvl_usd"] == pytest.approx(15308839626)
    assert lido["apy"] == pytest.approx(2.53323)
    assert lido["apy_base"] == pytest.approx(2.53323)
    assert lido["apy_reward"] is None
    assert lido["stablecoin"] is False
    assert lido["il_risk"] == "no"
    assert lido["exposure"] == "single"
    assert lido["outlier"] is False
    assert lido["predicted_class"] == "Stable/Up"

    usual = next(pool for pool in pools if pool["pool"] == "55b0893b-1dbb-47fd-9912-5e439cd3d511")
    assert usual["apy_base"] is None and usual["apy_reward"] == pytest.approx(5.78268)

    morpho = next(pool for pool in pools if pool["pool"] == "32f586b4-5358-5aa2-88ee-c842139e7023")
    assert morpho["chain"] == "Robinhood Chain"
    assert morpho["stablecoin"] is True
    assert morpho["apy_reward"] == pytest.approx(3.1613)

    outlier = next(pool for pool in pools if pool["pool"] == "65d6678b-0d63-57f5-9bbe-b0df84c31d12")
    assert outlier["outlier"] is True
    assert outlier["apy"] == pytest.approx(49.61468)


def test_parse_pools_accepts_plain_list_and_rejects_error_status(defillama_module):
    payload = fixture_json("yields_pools.json")
    assert len(defillama_module.parse_pools(payload["data"])) == 17
    with pytest.raises(defillama_module.FetchError):
        defillama_module.parse_pools({"status": "error", "data": []})
    with pytest.raises(defillama_module.FetchError):
        defillama_module.parse_pools({"status": "success"})
    with pytest.raises(defillama_module.FetchError):
        defillama_module.parse_pools("nope")


def test_filter_pools_defaults_hide_outliers_and_sort_by_tvl(defillama_module):
    pools = defillama_module.parse_pools(fixture_json("yields_pools.json"))
    count, rows = defillama_module.filter_pools(pools)
    assert count == 16
    assert len(rows) == 15
    assert rows[0]["project"] == "lido"
    assert rows[0]["tvl_usd"] == pytest.approx(15308839626)
    tvls = [row["tvl_usd"] for row in rows]
    assert tvls == sorted(tvls, reverse=True)
    assert all(row["outlier"] is False for row in rows)


def test_filter_pools_outlier_toggle(defillama_module):
    pools = defillama_module.parse_pools(fixture_json("yields_pools.json"))
    count, rows = defillama_module.filter_pools(pools, include_outliers=True, sort="apy", limit=1)
    assert count == 17
    assert rows[0]["project"] == "dedust" and rows[0]["outlier"] is True
    assert rows[0]["apy"] == pytest.approx(49.61468)
    _, default_rows = defillama_module.filter_pools(pools, sort="apy", limit=1)
    assert default_rows[0]["project"] == "uniswap-v3"
    assert default_rows[0]["apy"] == pytest.approx(31.07875)


def test_filter_pools_chain_project_symbol_and_stablecoin_filters(defillama_module):
    pools = defillama_module.parse_pools(fixture_json("yields_pools.json"))
    assert defillama_module.filter_pools(pools, chain="ethereum")[0] == 13  # case-insensitive
    assert defillama_module.filter_pools(pools, project="AAVE-V3")[0] == 7
    assert defillama_module.filter_pools(pools, symbol="usdc")[0] == 3
    assert defillama_module.filter_pools(pools, stablecoin_only=True)[0] == 9
    count, rows = defillama_module.filter_pools(
        pools, chain="Ethereum", stablecoin_only=True, min_tvl=100_000_000
    )
    assert count == 7
    assert all(row["chain"] == "Ethereum" and row["stablecoin"] for row in rows)
    count, rows = defillama_module.filter_pools(pools, chain="Base")
    assert count == 1 and rows[0]["project"] == "aave-v3" and rows[0]["symbol"] == "CBBTC"
    assert defillama_module.filter_pools(pools, chain="Nowhere")[0] == 0


def test_filter_pools_apy_bands_and_sorts(defillama_module):
    pools = defillama_module.parse_pools(fixture_json("yields_pools.json"))
    assert defillama_module.filter_pools(pools, min_apy=5.0, stablecoin_only=True)[0] == 4
    assert defillama_module.filter_pools(pools, min_apy=5.0, max_apy=6.0)[0] == 2
    assert defillama_module.filter_pools(pools, min_apy=1000.0)[0] == 0
    _, rows = defillama_module.filter_pools(pools, sort="apy_reward", limit=1)
    assert rows[0]["symbol"] == "BUSD0" and rows[0]["apy_reward"] == pytest.approx(5.78268)
    _, rows = defillama_module.filter_pools(pools, sort="apy_mean_30d", limit=1)
    assert rows[0]["project"] == "uniswap-v3"
    _, rows = defillama_module.filter_pools(pools, sort="apy_base", limit=1)
    assert rows[0]["apy_base"] == pytest.approx(31.07875)


def test_filter_pools_limit_and_bad_sort(defillama_module):
    pools = defillama_module.parse_pools(fixture_json("yields_pools.json"))
    count, rows = defillama_module.filter_pools(pools, limit=3)
    assert count == 16 and len(rows) == 3
    with pytest.raises(ValueError):
        defillama_module.filter_pools(pools, sort="bogus")


# ── protocols ──────────────────────────────────────────────────────────────────


def test_parse_protocols_normalises_real_fixture(defillama_module):
    rows = defillama_module.parse_protocols(fixture_json("protocols_list.json"))
    assert len(rows) == 14
    aave = next(row for row in rows if row["protocol"] == "aave-v3")
    assert aave["name"] == "Aave V3"
    assert aave["category"] == "Lending"
    assert aave["tvl_usd"] == pytest.approx(12883728564)
    assert aave["change_1d_pct"] == pytest.approx(0.8653530685235324)
    assert aave["change_7d_pct"] == pytest.approx(1.326953680888579)
    assert "Ethereum" in aave["chains"] and len(aave["chains"]) == 21
    assert aave["url"]
    with pytest.raises(defillama_module.FetchError):
        defillama_module.parse_protocols({"not": "a list"})


def test_filter_protocols_chain_category_tvl_and_sort(defillama_module):
    rows = defillama_module.parse_protocols(fixture_json("protocols_list.json"))
    assert defillama_module.filter_protocols(rows, chain="base")[0] == 9
    lend, lend_rows = defillama_module.filter_protocols(rows, category="Lending")
    assert lend == 3 and {row["protocol"] for row in lend_rows} == {"aave-v3", "morpho-blue", "compound-v3"}
    count, _ = defillama_module.filter_protocols(rows, chain="Base", category="Lending")
    assert count == 3
    count, _ = defillama_module.filter_protocols(rows, min_tvl=5_000_000_000)
    assert count == 5
    _, by_1d = defillama_module.filter_protocols(rows, sort="change_1d", limit=1)
    assert by_1d[0]["protocol"] == "lido-liquid-staking"
    _, by_7d = defillama_module.filter_protocols(rows, sort="change_7d", limit=1)
    assert by_7d[0]["protocol"] == "lido-liquid-staking"
    count, limited = defillama_module.filter_protocols(rows, limit=2)
    assert count == 14 and len(limited) == 2
    with pytest.raises(ValueError):
        defillama_module.filter_protocols(rows, sort="mcap")


def test_valid_slug(defillama_module):
    assert defillama_module.valid_slug("uniswap-v3") == "uniswap-v3"
    assert defillama_module.valid_slug("ether.fi-stake") == "ether.fi-stake"
    assert defillama_module.valid_slug("../etc/passwd") is None
    assert defillama_module.valid_slug("a/b") is None
    assert defillama_module.valid_slug("has space") is None
    assert defillama_module.valid_slug("") is None
    assert defillama_module.valid_slug("a" * 100) is None


def test_parse_protocol_history_and_window(defillama_module):
    payload = fixture_json("protocol_history_uniswap_v3.json")
    history = defillama_module.parse_protocol_history(payload, "uniswap-v3")
    assert history["protocol"] == "uniswap-v3"
    assert history["name"] == "Uniswap V3"
    assert history["category"] == "Dexs"
    assert history["point_count"] == 120 and len(history["points"]) == 120
    assert history["current_tvl_usd"] == pytest.approx(1141304190)
    assert history["points"][-1]["date"] == "2026-12-31"
    assert history["points"][0]["date"] < history["points"][-1]["date"]
    stamps = [point["timestamp"] for point in history["points"]]
    assert stamps == sorted(stamps)
    assert history["chain_tvls"][0]["chain"] == "Ethereum"
    assert history["chain_tvls"][0]["tvl_usd"] == pytest.approx(621556690.53473)
    assert history["chain_tvls"][1]["chain"] == "Base"
    assert [row["tvl_usd"] for row in history["chain_tvls"]] == sorted(
        (row["tvl_usd"] for row in history["chain_tvls"]), reverse=True
    )

    window = defillama_module.window_history(history, days=90)
    assert window["days"] == 90
    latest_ts = history["points"][-1]["timestamp"]
    assert window["point_count"] == len(window["points"]) < 120
    assert all(point["timestamp"] >= latest_ts - 90 * 86400 for point in window["points"])
    changes = window["change_pct"]
    assert set(changes) == {"1d", "7d", "30d", "90d"}
    assert all(changes[key] is not None for key in changes)
    # the 90d change equals the formula from the reference point at or before 90 days ago
    target = latest_ts - 90 * 86400
    reference = max(
        (point for point in history["points"] if point["timestamp"] <= target),
        key=lambda point: point["timestamp"],
    )
    expected = (history["current_tvl_usd"] - reference["tvl_usd"]) / reference["tvl_usd"] * 100
    assert changes["90d"] == pytest.approx(expected)
    # windowing does not mutate the cached history
    assert len(history["points"]) == 120
    short = defillama_module.window_history(history, days=7)
    assert short["point_count"] < window["point_count"]
    with pytest.raises(defillama_module.FetchError):
        defillama_module.parse_protocol_history([], "x")


# ── stablecoins ────────────────────────────────────────────────────────────────


def test_parse_stablecoins_normalises_real_fixture(defillama_module):
    rows = defillama_module.parse_stablecoins(fixture_json("stablecoins.json"))
    assert len(rows) == 15
    usdt = next(row for row in rows if row["id"] == "1")
    assert usdt["symbol"] == "USDT" and usdt["name"] == "Tether"
    assert usdt["peg_type"] == "peggedUSD" and usdt["peg_mechanism"] == "fiat-backed"
    assert usdt["price"] == pytest.approx(0.9988)
    assert usdt["peg_deviation_pct"] == pytest.approx(-0.12)
    assert usdt["deviation_note"] is None
    assert usdt["circulating"] == pytest.approx(169147835055.49432)
    assert usdt["circulating_usd"] == pytest.approx(169147835055.49432 * 0.9988)
    day = usdt["flows"]["day"]
    assert day["abs"] == pytest.approx(-18034596.14517212)
    assert day["pct"] == pytest.approx(-18034596.14517212 / 169165869651.6395 * 100)
    assert set(usdt["flows"]) == {"day", "week", "month"}
    assert usdt["chain_count"] > 10

    eurc = next(row for row in rows if row["id"] == "50")
    assert eurc["peg_type"] == "peggedEUR"
    assert eurc["peg_deviation_pct"] is None
    assert "non-USD peg" in eurc["deviation_note"]
    assert eurc["price"] == pytest.approx(1.05355703)

    unquoted = next(row for row in rows if row["id"] == "264")
    assert unquoted["price"] is None
    assert unquoted["peg_deviation_pct"] is None
    assert unquoted["deviation_note"] == "no price quote"
    assert unquoted["circulating_usd"] is None

    ustc = next(row for row in rows if row["symbol"] == "USTC")
    assert ustc["peg_deviation_pct"] == pytest.approx(-100.0)

    with pytest.raises(defillama_module.FetchError):
        defillama_module.parse_stablecoins({"nope": []})


def test_filter_stablecoins_defaults_peg_supply_and_sorting(defillama_module):
    rows = defillama_module.parse_stablecoins(fixture_json("stablecoins.json"))
    count, top = defillama_module.filter_stablecoins(rows)
    assert count == 14  # all peggedUSD assets (EURC excluded)
    assert top[0]["symbol"] == "USDT" and top[1]["symbol"] == "USDC"
    assert all(row["peg_type"] == "peggedUSD" for row in top)
    supplies = [row["circulating_usd"] for row in top if row["circulating_usd"] is not None]
    assert supplies == sorted(supplies, reverse=True)
    assert top[-1]["circulating_usd"] is None  # no-quote assets sort last

    count, depegged = defillama_module.filter_stablecoins(rows, sort="deviation", limit=2)
    assert count == 14
    assert depegged[0]["symbol"] == "USTC"  # -100%
    assert depegged[1]["symbol"] == "DEUSD"

    count, all_rows = defillama_module.filter_stablecoins(rows, peg_type="all", limit=200)
    assert count == 15 and any(row["symbol"] == "EURC" for row in all_rows)
    assert defillama_module.filter_stablecoins(rows, peg_type="eur")[0] == 1
    assert defillama_module.filter_stablecoins(rows, peg_type="peggedEUR")[1][0]["symbol"] == "EURC"

    count, usdt = defillama_module.filter_stablecoins(rows, symbol="usdt")
    assert count == 1 and usdt[0]["id"] == "1"
    count, big = defillama_module.filter_stablecoins(rows, min_supply_usd=50_000_000_000)
    assert count == 2 and {row["symbol"] for row in big} == {"USDT", "USDC"}
    assert defillama_module.filter_stablecoins(rows, min_supply_usd=100_000_000_000)[0] == 1
    count, by_flow = defillama_module.filter_stablecoins(rows, sort="flow_1d", limit=1)
    assert by_flow[0]["symbol"] == "USDe"  # largest absolute 1d change in the fixture
    count, limited = defillama_module.filter_stablecoins(rows, limit=3)
    assert count == 14 and len(limited) == 3
    with pytest.raises(ValueError):
        defillama_module.filter_stablecoins(rows, sort="bogus")


def test_normalise_peg_type(defillama_module):
    assert defillama_module.normalise_peg_type("usd") == "peggedUSD"
    assert defillama_module.normalise_peg_type("peggedUSD") == "peggedUSD"
    assert defillama_module.normalise_peg_type("eur") == "peggedEUR"
    assert defillama_module.normalise_peg_type("peggedEUR") == "peggedEUR"
    assert defillama_module.normalise_peg_type("all") is None
    assert defillama_module.normalise_peg_type("") is None
    assert defillama_module.normalise_peg_type("*") is None


# ── fixtures sanity ────────────────────────────────────────────────────────────


def test_fixtures_are_trimmed_real_responses():
    pools = fixture_json("yields_pools.json")
    assert pools["status"] == "success" and isinstance(pools["data"], list)
    protocols = fixture_json("protocols_list.json")
    assert isinstance(protocols, list) and protocols[0]["slug"] == "aave-v3"
    history = fixture_json("protocol_history_uniswap_v3.json")
    assert history["name"] == "Uniswap V3" and len(history["tvl"]) == 120
    stable = fixture_json("stablecoins.json")
    assert isinstance(stable["peggedAssets"], list) and len(stable["peggedAssets"]) == 15
