"""Offline provider tests: every fetch goes through FakeServices(http=FakeHttp(...))."""

from __future__ import annotations

import pytest
from conftest import (
    AV_HISTORY,
    AV_QUOTE,
    CLOCK,
    COINBASE_CANDLES,
    COINBASE_TICKER,
    ECB,
    FINNHUB_QUOTE,
    FMP_HISTORY,
    FMP_QUOTE,
    FRANKFURTER,
    KRAKEN_OHLC,
    KRAKEN_TICKER,
    TWELVEDATA_HISTORY,
    TWELVEDATA_QUOTE,
    FakeHttp,
    fixture_json,
    fixture_text,
    json_response,
    submodule,
    text_response,
)

from hermes_sdk import HttpError
from hermes_sdk.testing import FakePolicy, FakeServices


@pytest.fixture(scope="module")
def providers():
    return submodule("providers")


def services_with(routes, *, policy=None, secrets=None):
    fake_http = FakeHttp(routes)
    fake = FakeServices(http=fake_http, policy=policy, secrets=secrets or {})
    return fake.to_services(), fake_http, fake


# ── crypto quotes ──────────────────────────────────────────────────────────────


def test_coinbase_quote_parses_fixture(providers):
    services, http, fake = services_with([("GET", COINBASE_TICKER, json_response(fixture_json("coinbase_ticker_btc_usd.json")))])
    try:
        quote = providers.coinbase_quote(services, "BTC-USD", now=CLOCK, timeout=17.0)
        assert quote["price"] == 49169.18
        assert quote["bid"] == 49169.18 and quote["ask"] == 49169.19
        assert quote["volume"] == 19585.10329309
        assert quote["provider"] == "coinbase" and quote["delay"] == "realtime"
        assert quote["as_of"] == "2026-12-31T20:45:54Z"
        assert quote["pct_change"] is None and quote["week52_high"] is None
        assert http.requests[0]["timeout"] == 17.0
        assert "EvaMarketAlerts" in http.requests[0]["headers"]["User-Agent"]
        assert "/products/BTC-USD/ticker" in http.urls()[0]
    finally:
        fake.dispose()


def test_kraken_quote_parses_fixture_and_derives_day_change(providers):
    services, http, fake = services_with([("GET", KRAKEN_TICKER, json_response(fixture_json("kraken_ticker_xbtusd.json")))])
    try:
        quote = providers.kraken_quote(services, "BTC-USD", now=CLOCK)
        assert quote["price"] == 49178.6
        assert quote["previous_close"] == 49947.5
        assert quote["change"] == pytest.approx(49178.6 - 49947.5)
        assert quote["pct_change"] == pytest.approx((49178.6 - 49947.5) / 49947.5 * 100, abs=1e-4)
        assert quote["bid"] == 49179.5 and quote["ask"] == 49179.6
        assert quote["volume"] == 8582.20286759
        assert quote["day_high"] == 51674.0 and quote["day_low"] == 48179.0
        assert quote["provider"] == "kraken" and quote["delay"] == "realtime"
        assert "pair=XBTUSD" in http.urls()[0]
    finally:
        fake.dispose()


def test_kraken_quote_errors_are_reported(providers):
    services, _, fake = services_with([("GET", KRAKEN_TICKER, json_response({"error": ["EQuery:Unknown asset pair"], "result": {}}))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.kraken_quote(services, "NOPE-USD", now=CLOCK)
        assert info.value.kind == "no_data" and "Unknown asset pair" in str(info.value)
    finally:
        fake.dispose()


# ── FX quotes ──────────────────────────────────────────────────────────────────


def test_frankfurter_rate_and_fallback_domain(providers):
    services, http, fake = services_with(
        [
            ("GET", "api.frankfurter.dev", HttpError("upstream down", "failed")),
            ("GET", "api.frankfurter.app", json_response(fixture_json("frankfurter_latest_eur_usd.json"))),
        ]
    )
    try:
        info = providers.frankfurter_rate(services, "EUR", "USD")
        assert info == {"rate": 1.0585, "date": "2026-12-31", "provider": "frankfurter"}
        assert len(http.requests) == 2
        assert "api.frankfurter.dev/v1/latest?base=EUR&symbols=USD" in http.urls()[0]
        assert "api.frankfurter.app/latest?from=EUR&to=USD" in http.urls()[1]
    finally:
        fake.dispose()


def test_frankfurter_rate_missing_currency_is_no_data(providers):
    services, _, fake = services_with([("GET", FRANKFURTER, json_response({"base": "EUR", "rates": {}}))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.frankfurter_rate(services, "EUR", "XYZ")
        assert info.value.kind == "no_data" and "no rate for EUR/XYZ" in str(info.value)
    finally:
        fake.dispose()


def test_ecb_rate_parses_daily_xml(providers):
    services, _, fake = services_with([("GET", ECB, text_response(fixture_text("ecb_daily.xml"), 200, "application/xml"))])
    try:
        info = providers.ecb_rate(services, "EUR", "USD")
        assert info["rate"] == pytest.approx(1.0585)
        assert info["date"] == "2026-12-31" and info["provider"] == "ecb"
        cross = providers.ecb_rate(services, "USD", "JPY")
        assert cross["rate"] == pytest.approx(172.11 / 1.0585)
        with pytest.raises(providers.FetchError) as info2:
            providers.ecb_rate(services, "EUR", "XYZ")
        assert info2.value.kind == "no_data"
    finally:
        fake.dispose()


# ── equity quotes ──────────────────────────────────────────────────────────────


def test_finnhub_quote(providers):
    services, http, fake = services_with([("GET", FINNHUB_QUOTE, json_response(fixture_json("finnhub_quote_aapl.json")))])
    try:
        quote = providers.finnhub_quote(services, "AAPL", "testkey", now=CLOCK)
        assert quote["price"] == 337.25 and quote["previous_close"] == 339.98
        assert quote["pct_change"] == pytest.approx(-0.80152094)
        assert quote["day_high"] == 340.19 and quote["day_low"] == 335.1
        assert quote["provider"] == "finnhub" and quote["delay"] == "realtime"
        assert quote["as_of"] == "2026-12-31T20:41:00Z"
        assert "symbol=AAPL" in http.urls()[0] and "token=testkey" in http.urls()[0]
    finally:
        fake.dispose()


def test_twelvedata_quote_includes_52_week_range(providers):
    services, _, fake = services_with([("GET", TWELVEDATA_QUOTE, json_response(fixture_json("twelvedata_quote_aapl.json")))])
    try:
        quote = providers.twelvedata_quote(services, "AAPL", "testkey", now=CLOCK)
        assert quote["price"] == 337.34
        assert quote["pct_change"] == pytest.approx(-0.77651947)
        assert quote["week52_high"] == 360.82999 and quote["week52_low"] == 243.42
        assert quote["volume"] == 615826
        assert quote["currency"] == "USD" and quote["delay"] == "realtime"
    finally:
        fake.dispose()


def test_twelvedata_error_payload_maps_to_auth_and_scrubs_key(providers):
    key = "super-secret-twelvedata-key"
    payload = {"code": 401, "message": f"Invalid API key {key}. Please check your key.", "status": "error"}
    services, _, fake = services_with([("GET", TWELVEDATA_QUOTE, json_response(payload, status=401))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.twelvedata_quote(services, "AAPL", key, now=CLOCK)
        message = str(info.value)
        assert info.value.kind == "auth"
        assert key not in message and "***" in message
        assert "api.twelvedata.com" not in message
    finally:
        fake.dispose()


def test_fmp_quote(providers):
    services, _, fake = services_with([("GET", FMP_QUOTE, json_response(fixture_json("fmp_quote_aapl.json")))])
    try:
        quote = providers.fmp_quote(services, "AAPL", "testkey", now=CLOCK)
        assert quote["price"] == 268.47
        assert quote["pct_change"] == pytest.approx(-0.48189)
        assert quote["week52_high"] == 277.32 and quote["week52_low"] == 169.21
        assert quote["delay"] == "eod" and quote["provider"] == "fmp"
        assert quote["as_of"] == "2025-11-07T21:00:02Z"
    finally:
        fake.dispose()


def test_alphavantage_quote_parses_percent_string(providers):
    services, _, fake = services_with([("GET", AV_QUOTE, json_response(fixture_json("alphavantage_global_quote_ibm.json")))])
    try:
        quote = providers.alphavantage_quote(services, "IBM", "testkey", now=CLOCK)
        assert quote["price"] == 285.59
        assert quote["pct_change"] == pytest.approx(0.3796)
        assert quote["previous_close"] == 284.51
        assert quote["delay"] == "eod"
        assert quote["as_of"] == "2026-12-30T00:00:00Z"
    finally:
        fake.dispose()


def test_alphavantage_rate_limit_note(providers):
    payload = {"Note": "Thank you for using Alpha Vantage! Our standard API rate limit is 25 requests per day."}
    services, _, fake = services_with([("GET", AV_QUOTE, json_response(payload))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.alphavantage_quote(services, "IBM", "testkey", now=CLOCK)
        assert info.value.kind == "rate_limit" and "rate limit" in str(info.value)
    finally:
        fake.dispose()


@pytest.mark.parametrize(
    ("payload", "kind"),
    [
        ({"error": "Invalid API key"}, "auth"),
        ({"Error Message": "Invalid API call"}, "http"),
    ],
)
def test_equity_provider_error_payloads(providers, payload, kind):
    services, _, fake = services_with([("GET", FINNHUB_QUOTE, json_response(payload))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.finnhub_quote(services, "AAPL", "testkey", now=CLOCK)
        assert info.value.kind == kind
    finally:
        fake.dispose()


# ── history ────────────────────────────────────────────────────────────────────


def test_coinbase_candles_fixture_mapping_and_sorting(providers):
    services, http, fake = services_with([("GET", COINBASE_CANDLES, json_response(fixture_json("coinbase_candles_btc_usd.json")))])
    try:
        bars = providers.coinbase_candles(services, "BTC-USD", "1h", since=None)
        assert len(bars) == 12
        assert bars[0]["t"] <= bars[-1]["t"]
        assert bars[-1]["t"] == "2026-12-31T20:00:00Z"
        # Coinbase row: [time, low, high, open, close, volume]
        raw = fixture_json("coinbase_candles_btc_usd.json")
        last_row = max(raw, key=lambda row: row[0])
        assert bars[-1] == {
            "t": "2026-12-31T20:00:00Z",
            "o": last_row[3],
            "h": last_row[2],
            "l": last_row[1],
            "c": last_row[4],
            "v": last_row[5],
        }
        assert "granularity=3600" in http.urls()[0]
    finally:
        fake.dispose()


def test_coinbase_candles_since_filter_and_unsupported_interval(providers):
    services, _, fake = services_with([("GET", COINBASE_CANDLES, json_response(fixture_json("coinbase_candles_btc_usd.json")))])
    try:
        bars = providers.coinbase_candles(services, "BTC-USD", "1h", since=CLOCK - 2 * 3600)
        assert 1 <= len(bars) <= 3
        with pytest.raises(providers.FetchError) as info:
            providers.coinbase_candles(services, "BTC-USD", "4h")
        assert info.value.kind == "unsupported"
    finally:
        fake.dispose()


def test_kraken_candles_fixture(providers):
    services, http, fake = services_with([("GET", KRAKEN_OHLC, json_response(fixture_json("kraken_ohlc_xbtusd.json")))])
    try:
        bars = providers.kraken_candles(services, "BTC-USD", "1h", since=None)
        assert len(bars) == 24
        assert bars[0]["t"] <= bars[-1]["t"]
        # Kraken row: [time, open, high, low, close, vwap, volume, count]
        assert bars[0]["o"] == 60599.0 and bars[0]["h"] == 60624.0
        assert bars[0]["l"] == 60370.4 and bars[0]["c"] == 60427.8 and bars[0]["v"] == 146.68816159
        assert "pair=XBTUSD" in http.urls()[0] and "interval=60" in http.urls()[0]
    finally:
        fake.dispose()


def test_twelvedata_history_fixture(providers):
    services, _, fake = services_with([("GET", TWELVEDATA_HISTORY, json_response(fixture_json("twelvedata_time_series_aapl.json")))])
    try:
        bars = providers.twelvedata_history(services, "AAPL", "1d", 50, "testkey", now=CLOCK)
        assert len(bars) == 5
        assert bars[0]["t"] == "2026-12-24T00:00:00Z" and bars[-1]["t"] == "2026-12-31T00:00:00Z"
        assert bars[-1]["c"] == 337.34 and bars[-1]["v"] == 615826
    finally:
        fake.dispose()


def test_fmp_history_and_resample(providers):
    services, http, fake = services_with([("GET", FMP_HISTORY, json_response(fixture_json("fmp_historical_aapl.json")))])
    try:
        bars = providers.fmp_history(services, "AAPL", "2024-01-01", "2024-02-05", "testkey")
        assert len(bars) == 14
        assert bars[0]["t"] == "2024-01-02T00:00:00Z" and bars[-1]["c"] == 196.1
        assert "from=2024-01-01" in http.urls()[0] and "to=2024-02-05" in http.urls()[0]

        weekly = providers.resample_daily_bars(bars, "1w")
        assert len(weekly) == 3  # ISO weeks of Jan 1, Jan 8 and Jan 29 (gaps in the fixture)
        assert weekly[0]["t"] == "2024-01-01T00:00:00Z"
        assert weekly[0]["o"] == 188.1 and weekly[0]["c"] == 189.2
        assert weekly[0]["h"] == 190.1 and weekly[0]["l"] == 187.6
        assert weekly[0]["v"] == 1000000 + 1100000 + 1200000 + 900000
        assert weekly[-1]["t"] == "2024-01-29T00:00:00Z" and weekly[-1]["c"] == 196.1
        monthly = providers.resample_daily_bars(bars, "1mo")
        assert [row["t"] for row in monthly] == ["2024-01-01T00:00:00Z", "2024-02-01T00:00:00Z"]
        assert monthly[0]["o"] == 188.1 and monthly[0]["c"] == 194.8
        assert monthly[1]["c"] == 196.1
    finally:
        fake.dispose()


def test_alphavantage_history_fixture(providers):
    services, _, fake = services_with([("GET", AV_HISTORY, text_response(fixture_text("alphavantage_time_series_daily_ibm.json"), 200, "application/json"))])
    try:
        bars = providers.alphavantage_history(services, "IBM", "testkey")
        assert len(bars) == 5
        assert bars[0]["t"] == "2026-12-23T00:00:00Z" and bars[-1]["c"] == 285.59
    finally:
        fake.dispose()


# ── transport / policy / errors ────────────────────────────────────────────────


def test_policy_blocked_host_is_refused_before_http(providers):
    services, http, fake = services_with(
        [("GET", COINBASE_TICKER, json_response(fixture_json("coinbase_ticker_btc_usd.json")))],
        policy=FakePolicy(blocked_hosts={"api.exchange.coinbase.com"}),
    )
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.coinbase_quote(services, "BTC-USD", now=CLOCK)
        assert info.value.kind == "blocked"
        assert "blocked by host policy" in str(info.value)
        assert http.requests == []
    finally:
        fake.dispose()


def test_missing_services_http_reports_unavailable(providers):
    fake = FakeServices()
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.coinbase_quote(fake.to_services(), "BTC-USD", now=CLOCK)
        # FakeServices exposes a guarded placeholder whose call raises RuntimeError; the
        # provider layer maps any transport failure to a key-free FetchError.
        assert info.value.kind in ("network", "refused")
        assert "coinbase:" in str(info.value)
        assert "https://" not in str(info.value)
    finally:
        fake.dispose()


def test_http_errors_map_status_and_never_include_url_or_key(providers):
    key = "secret-av-key-123"
    services, _, fake = services_with(
        [("GET", AV_QUOTE, text_response(f"upstream error echoing {key}", 500))]
    )
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.alphavantage_quote(services, "IBM", key, now=CLOCK)
        message = str(info.value)
        assert info.value.kind == "http" and info.value.status == 500
        assert key not in message and "***" in message
        assert "https://" not in message and "alphavantage.co" not in message
    finally:
        fake.dispose()


def test_429_maps_to_rate_limit(providers):
    services, _, fake = services_with([("GET", FMP_QUOTE, text_response("Too Many Requests", 429))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.fmp_quote(services, "AAPL", "testkey", now=CLOCK)
        assert info.value.kind == "rate_limit"
    finally:
        fake.dispose()


def test_invalid_json_is_parse_error(providers):
    services, _, fake = services_with([("GET", COINBASE_TICKER, text_response("not json"))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.coinbase_quote(services, "BTC-USD", now=CLOCK)
        assert info.value.kind == "parse"
    finally:
        fake.dispose()


def test_http_service_exception_maps_to_network(providers):
    services, _, fake = services_with([("GET", COINBASE_TICKER, RuntimeError("socket closed"))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.coinbase_quote(services, "BTC-USD", now=CLOCK)
        assert info.value.kind == "network" and "RuntimeError" in str(info.value)
    finally:
        fake.dispose()


def test_http_error_from_sdk_maps_refused_to_blocked(providers):
    services, _, fake = services_with([("GET", COINBASE_TICKER, HttpError("refused by policy", "refused"))])
    try:
        with pytest.raises(providers.FetchError) as info:
            providers.coinbase_quote(services, "BTC-USD", now=CLOCK)
        assert info.value.kind == "blocked"
    finally:
        fake.dispose()
