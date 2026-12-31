"""Valuation: providers, manual prices, quote cache, FX and honest fallbacks (offline HTTP stubs)."""

from __future__ import annotations

from datetime import date, datetime, timezone

from hermes_sdk.testing import FakeServices

from conftest import (
    FakeHttp,
    add_account,
    add_tx,
    fx_historic,
    fx_latest,
    json_response,
    submodule,
)

quotes = submodule("portfolio_quotes")
TODAY = datetime.now(timezone.utc).date().isoformat()


# ── provider adapters (direct) ──────────────────────────────────────────────


def test_each_provider_parses_its_payload():
    http = FakeHttp(
        [
            ("GET", "finnhub.io/api/v1/quote?symbol=AAPL&token=fk", json_response({"c": 190.5, "t": 1767225600})),
            ("GET", "api.twelvedata.com/price?symbol=MSFT&apikey=tk", json_response({"price": "410.25"})),
            ("GET", "financialmodelingprep.com/stable/quote?symbol=IBM&apikey=mk", json_response([{"price": 250.10}])),
            (
                "GET",
                "alphavantage.co/query?function=GLOBAL_QUOTE&symbol=AV&apikey=ak",
                json_response({"Global Quote": {"05. price": "99.99", "07. latest trading day": "2026-12-30"}}),
            ),
            (
                "GET",
                "api.exchange.coinbase.com/products/BTC-USD/ticker",
                json_response({"price": "50000.00", "time": "2026-12-31T12:00:00Z"}),
            ),
        ]
    )
    with FakeServices(
        http=http,
        secrets={
            "EVA_FINANCE_FINNHUB_API_KEY": "fk",
            "EVA_FINANCE_TWELVE_DATA_API_KEY": "tk",
            "EVA_FINANCE_FMP_API_KEY": "mk",
            "EVA_FINANCE_ALPHA_VANTAGE_API_KEY": "ak",
        },
    ) as fakes:
        services = fakes.to_services()
        finnhub = quotes.fetch_finnhub(services, "AAPL", "fk")
        assert finnhub is not None and finnhub.price == 190.5 and finnhub.source == "finnhub"
        assert finnhub.quoted_at == "2026-01-01T00:00:00+00:00"
        twelve = quotes.fetch_twelve_data(services, "MSFT", "tk")
        assert twelve is not None and str(twelve.price) == "410.25" and twelve.source == "twelve_data"
        fmp = quotes.fetch_fmp(services, "IBM", "mk")
        assert fmp is not None and fmp.price == quotes.Decimal("250.10") and fmp.source == "fmp"
        alpha = quotes.fetch_alpha_vantage(services, "AV", "ak")
        assert alpha is not None and str(alpha.price) == "99.99" and alpha.source == "alpha_vantage"
        assert alpha.quoted_at.startswith("2026-12-30")
        coinbase = quotes.fetch_coinbase(services, "BTC-USD", "USD")
        assert coinbase is not None and str(coinbase.price) == "50000.00" and coinbase.source == "coinbase"
        assert coinbase.quoted_at == "2026-12-31T12:00:00+00:00"


def test_provider_errors_and_missing_keys_are_none():
    http = FakeHttp(
        [
            ("GET", "finnhub.io/api/v1/quote", json_response({"error": "invalid"}, status=401)),
            ("GET", "api.twelvedata.com/price", json_response({"code": 400, "message": "bad"})),
            ("GET", "financialmodelingprep.com", json_response({"error": "nope"})),
            ("GET", "alphavantage.co", json_response({"Note": "rate limit"})),
            ("GET", "api.exchange.coinbase.com", json_response({"message": "NotFound"}, status=404)),
        ]
    )
    with FakeServices(http=http) as fakes:
        services = fakes.to_services()
        assert quotes.fetch_quote(services, "AAPL", "USD", "equity") is None
        assert quotes.fetch_quote(services, "NOPE-USD", "USD", "crypto") is None
        assert quotes.fetch_quote(services, "BTC-USD", "USD", "crypto") is None


def test_provider_chain_order_prefers_finnhub_then_twelve():
    http = FakeHttp(
        [
            ("GET", "finnhub.io/api/v1/quote", json_response({}, status=500)),
            ("GET", "api.twelvedata.com/price", json_response({"price": "123.45"})),
        ]
    )
    with FakeServices(
        http=http,
        secrets={"EVA_FINANCE_FINNHUB_API_KEY": "fk", "EVA_FINANCE_TWELVE_DATA_API_KEY": "tk"},
    ) as fakes:
        services = fakes.to_services()
        result = quotes.fetch_quote(services, "AAPL", "USD", "equity")
        assert result is not None and result.source == "twelve_data"
        assert len(http.requests) == 2
        assert "finnhub" in http.requests[0]["url"]
        assert "twelvedata" in http.requests[1]["url"]
        assert "fk" in http.requests[0]["url"]  # key goes in the query, never logged by the plugin


def test_coinbase_product_validation_rejects_odd_symbols():
    assert quotes._coinbase_product("BTC", "USD") == "BTC-USD"
    assert quotes._coinbase_product("ETH", "EUR") == "ETH-EUR"
    assert quotes._coinbase_product("weird/symbol", "USD") is None
    assert quotes._coinbase_product("A" * 30, "USD") is None


# ── end-to-end valuation via tools ──────────────────────────────────────────


def test_coinbase_keyless_crypto_quote(make_host):
    http = FakeHttp(
        [
            (
                "GET",
                "api.exchange.coinbase.com/products/BTC-USD/ticker",
                json_response({"price": "50000.00", "time": "2026-12-31T12:00:00Z"}),
            )
        ]
    )
    host = make_host(http=http, settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "Crypto", "crypto", "USD")
        add_tx(host, account="Crypto", date="2026-01-15", type="buy", symbol="BTC-USD", quantity="0.5", price="40000")
        data = host.call_tool("portfolio_holdings", {})
        assert data["base_currency"] == "USD"
        assert data["stale"] is False
        assert data["priced_by_cost"] == 0
        pos = data["positions"][0]
        assert pos["symbol"] == "BTC-USD"
        assert pos["asset_class"] == "crypto"
        assert pos["quantity"] == "0.5"
        assert pos["market_price"] == "50000"
        assert pos["market_value"] == "25000.00"
        assert pos["cost_basis"] == "20000.00"
        assert pos["unrealized_pnl"] == "5000.00"
        assert pos["unrealized_pnl_pct"] == "25.00"
        assert pos["priced_by"] == "coinbase"
        assert pos["priced_at"] == "2026-12-31T12:00:00+00:00"
        assert pos["stale"] is False
        assert pos["fx_source"] == "same"
        assert len(http.requests) == 1
        assert "products/BTC-USD/ticker" in http.requests[0]["url"]


def test_manual_price_overrides_provider_and_clear_resumes_it(make_host):
    http = FakeHttp(
        [("GET", "finnhub.io/api/v1/quote?symbol=AAPL&token=fk", json_response({"c": 190.5, "t": 1767225600}))]
    )
    host = make_host(
        http=http,
        secrets={"EVA_FINANCE_FINNHUB_API_KEY": "fk"},
        settings={"base_currency": "USD", "auto_snapshot": False},
    )
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date="2026-01-05", type="buy", symbol="AAPL", quantity="10", price="100")
        price = host.call_tool("portfolio_price", {"symbol": "AAPL", "price": "200", "as_of": "2026-06-30"})
        assert price["manual"] is True and price["price"] == "200"
        assert price["as_of"].startswith("2026-06-30")

        manual = host.call_tool("portfolio_holdings", {})
        pos = manual["positions"][0]
        assert pos["priced_by"] == "manual"
        assert pos["market_price"] == "200"
        assert pos["market_value"] == "2000.00"
        assert pos["priced_at"].startswith("2026-06-30")
        assert http.requests == []  # manual price short-circuits every provider

        cleared = host.call_tool("portfolio_price", {"symbol": "AAPL", "clear": True})
        assert cleared["cleared"] is True
        live = host.call_tool("portfolio_holdings", {})
        pos = live["positions"][0]
        assert pos["priced_by"] == "finnhub"
        assert pos["market_price"] == "190.5"
        assert pos["market_value"] == "1905.00"
        assert len(http.requests) == 1


def test_stale_quote_cache_and_ttl(make_host):
    calls = {"n": 0}

    def responder():
        calls["n"] += 1
        return json_response({"c": 100 + calls["n"], "t": 1767225600})

    http = FakeHttp([("GET", "finnhub.io/api/v1/quote", responder)])
    host = make_host(
        http=http,
        secrets={"EVA_FINANCE_FINNHUB_API_KEY": "fk"},
        settings={"base_currency": "USD", "auto_snapshot": False, "quote_cache_ttl_seconds": 900},
    )
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date="2026-01-05", type="buy", symbol="AAPL", quantity="1", price="90")
        first = host.call_tool("portfolio_holdings", {})
        assert first["positions"][0]["market_price"] == "101"
        assert first["positions"][0]["priced_by"] == "finnhub"
        assert first["positions"][0]["stale"] is False
        second = host.call_tool("portfolio_holdings", {})
        assert second["positions"][0]["market_price"] == "101"  # fresh cache, no new request
        assert len(http.requests) == 1

        # TTL 0 always refetches
        host.services.settings.set("quote_cache_ttl_seconds", 0)
        third = host.call_tool("portfolio_holdings", {})
        assert third["positions"][0]["market_price"] == "102"
        assert len(http.requests) == 2

        # provider fails: stale cache is used and flagged
        http.routes = []
        fourth = host.call_tool("portfolio_holdings", {})
        pos = fourth["positions"][0]
        assert pos["market_price"] == "102"
        assert pos["priced_by"] == "finnhub"
        assert pos["stale"] is True
        assert "cached quote" in pos["stale_reason"]
        assert fourth["stale"] is True
        assert fourth["stale_positions"] == 1
        assert any("stale" in w for w in fourth["warnings"])


def test_no_provider_uses_cost_basis_and_marks_it(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host)
        add_tx(host, account="Brokerage", date="2026-01-05", type="buy", symbol="PRIV", quantity="10", price="100", fees="5")
        data = host.call_tool("portfolio_holdings", {})
        pos = data["positions"][0]
        assert pos["priced_by"] == "cost"
        assert pos["stale"] is True
        assert "cost basis" in pos["stale_reason"]
        assert pos["market_price"] == "100.5"
        assert pos["market_value"] == "1005.00"
        assert pos["unrealized_pnl"] == "0.00"
        assert data["priced_by_cost"] == 1
        assert data["stale"] is True
        assert any("cost basis" in w for w in data["warnings"])


def test_fx_historical_and_current_rates_from_frankfurter(make_host):
    http = FakeHttp(
        [
            fx_historic("EUR", "USD", "2025-01-10", "1.1"),
            fx_latest("EUR", "USD", "1.2", "2026-12-30"),
        ]
    )
    host = make_host(http=http, settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "Brokerage", "brokerage", "EUR")
        add_tx(
            host,
            account="Brokerage",
            date="2025-01-10",
            type="buy",
            symbol="SAP",
            quantity="10",
            price="100",
            currency="EUR",
        )
        data = host.call_tool("portfolio_holdings", {})
        assert data["fx_source"] == "frankfurter"
        assert data["fx_rates"]["EUR"]["rate"] == "1.2"
        assert data["fx_rates"]["EUR"]["source"] == "frankfurter"
        assert data["fx_rates"]["EUR"]["as_of"] == "2026-12-30"
        assert data["fx_rates"]["EUR"]["fallback"] is False
        pos = data["positions"][0]
        assert pos["currency"] == "EUR"
        assert pos["quantity"] == "10"
        assert pos["avg_cost"] == "100"
        assert pos["cost_basis_local"] == "1000.00"
        assert pos["cost_basis"] == "1100.00"  # 1000 EUR at trade-date 1.1
        assert pos["market_price"] == "100"  # cost fallback (no provider key)
        assert pos["market_value"] == "1200.00"  # 1000 EUR at current 1.2
        assert pos["unrealized_pnl"] == "100.00"
        assert pos["fx_rate"] == "1.2"
        assert pos["fx_source"] == "frankfurter"
        lot = pos["lots"][0]
        assert lot["fx_rate"] == "1.1"
        assert lot["fx_source"] == "frankfurter"
        assert lot["fx_fallback"] is False
        assert any("2025-01-10?base=EUR" in r["url"] for r in http.requests)
        assert any("/v1/latest?base=EUR" in r["url"] for r in http.requests)


def test_fx_trade_date_fallback_to_current_is_disclosed(make_host):
    http = FakeHttp(
        [
            ("GET", "api.frankfurter.dev/v1/2025-01-10?base=EUR", json_response({"error": "bad"}, status=404)),
            fx_latest("EUR", "USD", "1.2"),
        ]
    )
    host = make_host(http=http, settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "Brokerage", "brokerage", "EUR")
        add_tx(host, account="Brokerage", date="2025-01-10", type="buy", symbol="SAP", quantity="10", price="100", currency="EUR")
        data = host.call_tool("portfolio_holdings", {})
        pos = data["positions"][0]
        assert pos["cost_basis"] == "1200.00"  # current 1.2 used for the missing trade-date rate
        assert pos["fx_fallback"] is False  # current rate itself is fine
        lot = pos["lots"][0]
        assert lot["fx_source"] == "frankfurter-current-fallback"
        assert lot["fx_fallback"] is True
        assert data["fx_fallbacks"] == [
            {"currency": "EUR", "date": "2025-01-10", "rate": "1.2", "source": "frankfurter-current-fallback"}
        ]
        assert any("FX for 2025-01-10 unavailable" in w for w in data["warnings"])


def test_fx_unavailable_falls_back_to_one_with_warning(make_host):
    host = make_host(http=FakeHttp([]), settings={"base_currency": "USD", "auto_snapshot": False})
    with host:
        add_account(host, "Brokerage", "brokerage", "EUR")
        add_tx(host, account="Brokerage", date="2025-01-10", type="buy", symbol="SAP", quantity="10", price="100", currency="EUR")
        data = host.call_tool("portfolio_holdings", {})
        pos = data["positions"][0]
        assert pos["cost_basis"] == "1000.00"
        assert pos["fx_rate"] == "1"
        assert pos["fx_source"] == "unavailable"
        assert pos["fx_fallback"] is True
        assert pos["lots"][0]["fx_source"] == "unavailable"
        assert data["fx_rates"]["EUR"]["fallback"] is True
        assert any("current FX unavailable" in w for w in data["warnings"])


def test_summary_and_cash_currency_conversion(make_host):
    http = FakeHttp(
        [
            fx_historic("EUR", "USD", "2025-01-10", "1.1"),
            fx_latest("EUR", "USD", "1.2", "2026-12-30"),
            ("GET", "finnhub.io/api/v1/quote?symbol=SAP&token=fk", json_response({"c": 150.0})),
        ]
    )
    host = make_host(
        http=http,
        secrets={"EVA_FINANCE_FINNHUB_API_KEY": "fk"},
        settings={"base_currency": "USD", "auto_snapshot": False},
    )
    with host:
        add_account(host, "Euro Broker", "brokerage", "EUR")
        add_tx(host, account="Euro Broker", date="2025-01-10", type="deposit", amount="1000", currency="EUR")
        add_tx(host, account="Euro Broker", date="2025-01-10", type="buy", symbol="SAP", quantity="5", price="100", currency="EUR")
        data = host.call_tool("portfolio_holdings", {})
        assert data["positions"][0]["market_value"] == "900.00"  # 5*150 EUR * 1.2
        assert data["cash"][0]["currency"] == "EUR"
        assert data["cash"][0]["amount"] == "500.00"
        assert data["cash"][0]["amount_base"] == "600.00"
        assert data["totals"]["total_value"] == "1500.00"
        summary = host.call_tool("portfolio_summary", {})
        assert summary["total_value"] == "1500.00"
        assert summary["by_currency"][0]["currency"] == "EUR"
        assert summary["by_currency"][0]["total_value"] == "1500.00"
        assert summary["fx_rates"]["EUR"]["rate"] == "1.2"
        assert summary["priced_at"]
