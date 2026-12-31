"""Offline tests for the markets plugin: providers, service, cache, tools, CLI, util."""

from __future__ import annotations

import importlib
import json

import pytest

from conftest import CLOCK, PACKAGE, fetch_error, fixture_json, fixture_text, make_transport, submodule

from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

E_FINNHUB = "EVA_FINANCE_FINNHUB_API_KEY"
E_TWELVE = "EVA_FINANCE_TWELVE_DATA_API_KEY"
E_FMP = "EVA_FINANCE_FMP_API_KEY"
E_AV = "EVA_FINANCE_ALPHA_VANTAGE_API_KEY"


def _routes_coinbase_quote():
    return [("coinbase", "/ticker", fixture_json("coinbase_ticker_btc_usd.json"))]


# ── quotes: crypto ──────────────────────────────────────────────────────────

def test_quote_crypto_coinbase_keyless(plugin_module, build_service):
    service, transport, _ = build_service(_routes_coinbase_quote())
    quotes = service.quote("BTC-USD", "auto")
    assert len(quotes) == 1
    q = quotes[0]
    assert q["symbol"] == "BTC-USD"
    assert q["provider"] == "coinbase"
    assert q["delay"] == "realtime"
    assert q["price"] == pytest.approx(49169.18)
    assert q["currency"] == "USD"
    assert q["stale"] is False
    assert q["fetched_at"]
    assert q["as_of"].startswith("2026-12-31T20:45:54")
    assert transport.calls and transport.calls[0][0] == "coinbase"


def test_quote_bare_crypto_symbol_is_normalised_to_usd(plugin_module, build_service):
    service, transport, _ = build_service(
        [("coinbase", "/ticker", fixture_json("coinbase_ticker_btc_usd.json"))]
    )
    quotes = service.quote("BTC", "auto")
    assert quotes[0]["symbol"] == "BTC-USD"
    assert any("/BTC-USD/ticker" in url or "BTC-USD" in url for _p, url in transport.calls)


def test_quote_crypto_falls_back_to_kraken(plugin_module, build_service):
    routes = [
        ("coinbase", "/ticker", fetch_error("coinbase down", provider="coinbase")),
        ("kraken", "/Ticker", fixture_json("kraken_ticker_xbtusd.json")),
    ]
    service, transport, _ = build_service(routes)
    quotes = service.quote("BTC-USD")
    q = quotes[0]
    assert q["provider"] == "kraken"
    assert q["delay"] == "realtime"
    assert q["price"] == pytest.approx(49178.6)
    assert [c[0] for c in transport.calls][:2] == ["coinbase", "kraken"]


def test_quote_crypto_all_providers_failing_is_an_error_object(plugin_module, build_service):
    service, _, _ = build_service()  # no routes: every request fails
    with pytest.raises(Exception) as info:
        service.quote("BTC-USD")
    assert "All crypto quote providers failed" in str(info.value)


# ── quotes: equities ────────────────────────────────────────────────────────

def test_quote_equity_without_key_explains_which_key(plugin_module, build_service):
    service, _, _ = build_service()
    with pytest.raises(Exception) as info:
        service.quote("AAPL")
    text = str(info.value)
    assert E_FINNHUB in text and "crypto and FX quotes need no key" in text


def test_quote_equity_finnhub(plugin_module, build_service):
    service, transport, _ = build_service(
        [("finnhub", "/quote", fixture_json("finnhub_quote_aapl.json"))],
        secrets={E_FINNHUB: "test-key"},
    )
    q = service.quote("AAPL")[0]
    assert q["provider"] == "finnhub"
    assert q["delay"] == "realtime"
    assert q["price"] == pytest.approx(337.25)
    assert q["previous_close"] == pytest.approx(339.98)
    assert q["change"] == pytest.approx(-2.73)
    assert q["pct_change"] == pytest.approx(-0.80152094)
    assert q["day_high"] == pytest.approx(340.19)
    assert q["day_low"] == pytest.approx(335.1)
    assert "test-key" not in json.dumps(q)  # keys never appear in results


def test_quote_equity_falls_back_to_twelvedata(plugin_module, build_service):
    routes = [
        ("finnhub", "/quote", fetch_error("finnhub down", provider="finnhub")),
        ("twelvedata", "/quote", fixture_json("twelvedata_quote_aapl.json")),
    ]
    service, transport, _ = build_service(routes, secrets={E_FINNHUB: "k1", E_TWELVE: "k2"})
    q = service.quote("AAPL")[0]
    assert q["provider"] == "twelvedata"
    assert q["price"] == pytest.approx(337.34)
    assert q["previous_close"] == pytest.approx(339.98001, rel=1e-5)
    assert [c[0] for c in transport.calls][:2] == ["finnhub", "twelvedata"]


def test_quote_equity_fmp_is_labelled_eod(plugin_module, build_service):
    service, _, _ = build_service(
        [("fmp", "quote", fixture_json("fmp_quote_aapl.json"))], secrets={E_FMP: "k"}
    )
    q = service.quote("AAPL")[0]
    assert q["provider"] == "fmp"
    assert q["delay"] == "eod"
    assert q["price"] == pytest.approx(268.47)
    assert q["previous_close"] == pytest.approx(269.77)


def test_quote_equity_alphavantage_is_labelled_eod(plugin_module, build_service):
    service, _, _ = build_service(
        [("alphavantage", "GLOBAL_QUOTE", fixture_json("alphavantage_global_quote_ibm.json"))],
        secrets={E_AV: "k"},
    )
    q = service.quote("IBM")[0]
    assert q["provider"] == "alphavantage"
    assert q["delay"] == "eod"
    assert q["price"] == pytest.approx(285.59)
    assert q["previous_close"] == pytest.approx(284.51)
    assert q["day_high"] == pytest.approx(288.5799)


def test_quote_mixed_symbols_return_error_entries_for_the_failures(plugin_module, build_service):
    routes = routes = [
        ("coinbase", "/ticker", fixture_json("coinbase_ticker_btc_usd.json")),
        ("finnhub", "/quote", fetch_error("finnhub down", provider="finnhub")),
    ]
    service, _, _ = build_service(routes, secrets={E_FINNHUB: "k"})
    quotes = service.quote(["BTC-USD", "AAPL"])
    by_symbol = {q["symbol"]: q for q in quotes}
    assert by_symbol["BTC-USD"]["provider"] == "coinbase"
    assert "error" in by_symbol["AAPL"]


# ── quotes: FX ──────────────────────────────────────────────────────────────

def test_quote_fx_uses_frankfurter_eod(plugin_module, build_service):
    service, _, _ = build_service(
        [("frankfurter", "latest", fixture_json("frankfurter_latest_eur_usd.json"))]
    )
    q = service.quote("EUR/USD")[0]
    assert q["provider"] == "frankfurter"
    assert q["delay"] == "eod"
    assert q["currency"] == "USD"
    assert q["price"] == pytest.approx(1.0585)
    assert q["pct_change"] is None


def test_fx_quote_falls_back_to_ecb_xml(plugin_module, build_service):
    routes = [
        ("frankfurter", "", fetch_error("frankfurter down", provider="frankfurter")),
        ("ecb", "eurofxref-daily.xml", fixture_text("ecb_daily.xml")),
    ]
    service, transport, _ = build_service(routes)
    q = service.quote("EUR/USD")[0]
    assert q["provider"] == "ecb"
    assert q["price"] == pytest.approx(1.0585)
    providers = [c[0] for c in transport.calls]
    assert "frankfurter" in providers and providers[-1] == "ecb"


def test_fx_usd_cad_can_fall_back_to_bank_of_canada(plugin_module, build_service):
    routes = [
        ("frankfurter", "", fetch_error("frankfurter down", provider="frankfurter")),
        ("ecb", "eurofxref-daily.xml", fetch_error("ecb down", provider="ecb")),
        ("bank_of_canada", "FXUSDCAD", fixture_json("boc_usdcad.json")),
    ]
    service, _, _ = build_service(routes)
    q = service.quote("USD/CAD")[0]
    assert q["provider"] == "bank_of_canada"
    assert q["currency"] == "CAD"
    assert q["price"] and q["price"] > 0


# ── convert ─────────────────────────────────────────────────────────────────

def test_convert_latest_rate(plugin_module, build_service):
    service, _, _ = build_service(
        [("frankfurter", "latest", fixture_json("frankfurter_latest_eur_usd.json"))]
    )
    out = service.convert(100, "EUR", "USD")
    assert out["amount"] == pytest.approx(100)
    assert out["rate"] == pytest.approx(1.0585)
    assert out["converted"] == pytest.approx(105.85)
    assert out["provider"] == "frankfurter"
    assert out["delay"] == "eod"


def test_convert_historic_date_uses_frankfurter_date_path(plugin_module, build_service):
    service, transport, _ = build_service(
        [("frankfurter", "2024-01-02", fixture_json("frankfurter_historical_usd_eur_jpy.json"))]
    )
    out = service.convert(100, "USD", "JPY", "2024-01-02")
    assert out["rate"] == pytest.approx(142.1)
    assert out["converted"] == pytest.approx(14210.0)
    assert any("2024-01-02" in url for _p, url in transport.calls)


def test_convert_rejects_future_date_and_bad_currency(plugin_module, build_service):
    service, _, _ = build_service()
    with pytest.raises(ValueError):
        service.convert(10, "USD", "EUR", "2999-01-01")
    with pytest.raises(ValueError):
        service.convert(10, "USD", "US")  # not a three-letter ISO code
    with pytest.raises(Exception):
        service.convert(10, "USD", "ZZZ")  # provider cannot price it


# ── history ─────────────────────────────────────────────────────────────────

def test_history_crypto_keyless_coinbase_sorted_ascending(plugin_module, build_service):
    service, _, _ = build_service(
        [("coinbase", "/candles", fixture_json("coinbase_candles_btc_usd.json"))]
    )
    out = service.history("BTC-USD", "1d", limit=5)
    bars = out["bars"] if isinstance(out, dict) else out
    assert len(bars) <= 5 and bars
    times = [b["t"] for b in bars]
    assert times == sorted(times)
    assert set(bars[0]) >= {"t", "o", "h", "l", "c", "v"}


def test_history_crypto_kraken_fallback(plugin_module, build_service):
    routes = [
        ("coinbase", "/candles", fetch_error("coinbase down", provider="coinbase")),
        ("kraken", "OHLC", fixture_json("kraken_ohlc_xbtusd.json")),
    ]
    service, transport, _ = build_service(routes)
    out = service.history("BTC-USD", "1d", limit=10)
    bars = out["bars"] if isinstance(out, dict) else out
    assert bars
    providers = [c[0] for c in transport.calls]
    assert "kraken" in providers


def test_history_equity_needs_a_key(plugin_module, build_service):
    service, _, _ = build_service()
    with pytest.raises(Exception) as info:
        service.history("AAPL", "1d")
    assert E_TWELVE in str(info.value) or E_FMP in str(info.value)


def test_history_equity_twelvedata(plugin_module, build_service):
    service, _, _ = build_service(
        [("twelvedata", "time_series", fixture_json("twelvedata_time_series_aapl.json"))],
        secrets={E_TWELVE: "k"},
    )
    out = service.history("AAPL", "1d", limit=100)
    bars = out["bars"] if isinstance(out, dict) else out
    assert bars and all(b["c"] and b["o"] for b in bars)
    assert out.get("provider") in (None, "twelvedata") if isinstance(out, dict) else True


def test_history_equity_fmp(plugin_module, build_service):
    service, _, _ = build_service(
        [("fmp", "historical", fixture_json("fmp_historical_aapl.json"))], secrets={E_FMP: "k"}
    )
    out = service.history("AAPL", "1d", limit=50)
    bars = out["bars"] if isinstance(out, dict) else out
    assert bars and bars[0]["c"] == pytest.approx(188.95)


def test_history_rejects_fx_and_bad_interval(plugin_module, build_service):
    service, _, _ = build_service()
    with pytest.raises(Exception):
        service.history("EUR/USD", "1d")
    with pytest.raises(ValueError):
        service.history("BTC-USD", "17x")


# ── search ──────────────────────────────────────────────────────────────────

def test_search_crypto_keyless_using_coinbase_products(plugin_module, build_service):
    service, _, _ = build_service(
        [("coinbase", "/products", fixture_json("coinbase_products.json"))]
    )
    rows = service.search("AVNT", "crypto")
    assert isinstance(rows, list) and rows
    assert any("symbol" in r and "asset_class" in r for r in rows)
    assert all(r.get("asset_class") == "crypto" for r in rows)
    assert any(r.get("symbol") == "AVNT-USD" for r in rows)
    usd_rows = service.search("USD", "crypto")
    assert len(usd_rows) >= 2


def test_search_equity_uses_twelvedata_when_configured(plugin_module, build_service):
    service, _, _ = build_service(
        [("twelvedata", "symbol_search", fixture_json("twelvedata_symbol_search_aapl.json"))],
        secrets={E_TWELVE: "k"},
    )
    rows = service.search("apple", "equity")
    assert rows
    assert any(r.get("symbol") == "AAPL" for r in rows)


def test_search_equity_needs_a_key(plugin_module, build_service):
    service, _, _ = build_service()
    with pytest.raises(Exception) as info:
        service.search("apple", "equity")
    assert E_TWELVE in str(info.value)


def test_search_fx_is_refused(plugin_module, build_service):
    service, _, _ = build_service()
    with pytest.raises(Exception):
        service.search("EUR", "fx")


# ── provider inventory ──────────────────────────────────────────────────────

def test_providers_reports_key_state(plugin_module, build_service):
    service, _, _ = build_service(secrets={E_FINNHUB: "k"})
    rows = service.providers()
    by_id = {r["id"]: r for r in rows}
    assert {"coinbase", "kraken", "finnhub", "twelvedata", "fmp", "alphavantage", "frankfurter", "ecb", "bank_of_canada"} <= set(by_id)
    assert by_id["finnhub"]["configured"] is True
    assert by_id["twelvedata"]["configured"] is False
    assert by_id["coinbase"]["configured"] is True
    assert by_id["finnhub"]["key_env"] == E_FINNHUB
    assert by_id["fmp"]["delay"] == "eod"


# ── cache behaviour ─────────────────────────────────────────────────────────

def test_quote_is_cached_within_ttl_and_refetched_after(plugin_module, tmp_path):
    service_mod = submodule("markets_service")
    services = FakeServices(profile_home=tmp_path, secrets={}, settings={}).to_services()
    transport = make_transport(_routes_coinbase_quote())
    clock = {"now": CLOCK}
    service = service_mod.MarketService(
        services, transport=transport, clock=lambda: clock["now"]
    )
    first = service.quote("BTC-USD")[0]
    second = service.quote("BTC-USD")[0]
    assert first["price"] == second["price"]
    assert len([c for c in transport.calls if "ticker" in c[1]]) == 1
    clock["now"] = CLOCK + 3600
    service.quote("BTC-USD")
    assert len([c for c in transport.calls if "ticker" in c[1]]) == 2


def test_cache_ttl_zero_disables_caching(plugin_module, tmp_path):
    service_mod = submodule("markets_service")
    services = FakeServices(
        profile_home=tmp_path, secrets={}, settings={"cache_ttl_seconds": 0}
    ).to_services()
    transport = make_transport(_routes_coinbase_quote())
    service = service_mod.MarketService(services, transport=transport, clock=lambda: CLOCK)
    service.quote("BTC-USD")
    service.quote("BTC-USD")
    assert len([c for c in transport.calls if "ticker" in c[1]]) == 2


def test_stale_cached_quote_is_served_when_the_refresh_fails(plugin_module, tmp_path):
    service_mod = submodule("markets_service")
    services = FakeServices(profile_home=tmp_path, secrets={}, settings={}).to_services()
    routes = _routes_coinbase_quote()
    transport = make_transport(routes)
    clock = {"now": CLOCK}
    service = service_mod.MarketService(
        services, transport=transport, clock=lambda: clock["now"]
    )
    first = service.quote("BTC-USD")[0]
    # Expire the cache, then make every provider fail.
    transport.routes = [
        ("coinbase", "/ticker", fetch_error("down", provider="coinbase")),
        ("kraken", "/Ticker", fetch_error("down", provider="kraken")),
    ]
    clock["now"] = CLOCK + 3600
    again = service.quote("BTC-USD")[0]
    assert again["price"] == first["price"]
    assert again["stale"] is True


# ── tools through TestHost ──────────────────────────────────────────────────

def _tool_host(plugin_module, tmp_path, service):
    tools_mod = submodule("tools")
    services = FakeServices(profile_home=tmp_path, secrets={}, settings={})
    host = TestHost(plugin_module.plugin, services=services, plugin_id="markets")
    return host, tools_mod, services


def test_market_quote_tool_returns_quotes(plugin_module, tmp_path, monkeypatch):
    service, _, _ = _svc_for_tools(plugin_module, tmp_path)
    tools_mod = submodule("tools")
    monkeypatch.setattr(tools_mod, "MarketService", lambda services: service)
    host = TestHost(
        plugin_module.plugin,
        services=FakeServices(profile_home=tmp_path, secrets={}, settings={}),
        plugin_id="markets",
    )
    with host:
        out = host.call_tool("market_quote", {"symbols": "BTC-USD"})
    assert isinstance(out, list) and out[0]["provider"] == "coinbase"


def _svc_for_tools(plugin_module, tmp_path, routes=None, secrets=None):
    service_mod = submodule("markets_service")
    services = FakeServices(
        profile_home=tmp_path, secrets=secrets or {}, settings={}
    ).to_services()
    transport = make_transport(routes if routes is not None else _routes_coinbase_quote())
    return service_mod.MarketService(services, transport=transport, clock=lambda: CLOCK), transport, services


def test_market_quote_tool_maps_market_errors_to_toolerror(plugin_module, tmp_path, monkeypatch):
    service, _, _ = _svc_for_tools(plugin_module, tmp_path, routes=[])  # everything fails
    tools_mod = submodule("tools")
    monkeypatch.setattr(tools_mod, "MarketService", lambda services: service)
    host = TestHost(
        plugin_module.plugin,
        services=FakeServices(profile_home=tmp_path, secrets={}, settings={}),
        plugin_id="markets",
    )
    with host:
        out = host.call_tool("market_quote", {"symbols": "BTC-USD"})
    assert isinstance(out, ToolError)
    assert "All crypto quote providers failed" in out.message


def test_market_convert_tool(plugin_module, tmp_path, monkeypatch):
    routes = [("frankfurter", "latest", fixture_json("frankfurter_latest_eur_usd.json"))]
    service, _, _ = _svc_for_tools(plugin_module, tmp_path, routes=routes)
    tools_mod = submodule("tools")
    monkeypatch.setattr(tools_mod, "MarketService", lambda services: service)
    host = TestHost(
        plugin_module.plugin,
        services=FakeServices(profile_home=tmp_path, secrets={}, settings={}),
        plugin_id="markets",
    )
    with host:
        out = host.call_tool("market_convert", {"amount": 100, "to_currency": "USD", "from_currency": "EUR"})
    assert out["converted"] == pytest.approx(105.85)


def test_market_providers_tool(plugin_module, tmp_path, monkeypatch):
    service, _, _ = _svc_for_tools(plugin_module, tmp_path, routes=[])
    tools_mod = submodule("tools")
    monkeypatch.setattr(tools_mod, "MarketService", lambda services: service)
    host = TestHost(
        plugin_module.plugin,
        services=FakeServices(profile_home=tmp_path, secrets={}, settings={}),
        plugin_id="markets",
    )
    with host:
        out = host.call_tool("market_providers", {})
    assert isinstance(out, list) and any(r["id"] == "coinbase" for r in out)
