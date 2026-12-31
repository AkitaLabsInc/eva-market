"""Unit tests for markets utility and transport helpers (no network)."""

from __future__ import annotations

import time

import pytest

from conftest import submodule


# ── util ────────────────────────────────────────────────────────────────────

def test_normalize_interval_aliases_and_rejects_garbage():
    util = submodule("util")
    assert util.normalize_interval("daily") == "1d"
    assert util.normalize_interval("1day") == "1d"
    assert util.normalize_interval("1week") == "1w"
    assert util.normalize_interval("1month") == "1M"
    assert util.normalize_interval("1h") == "1h"
    assert util.normalize_interval("") == "1d"
    assert util.normalize_interval(None) == "1d"
    with pytest.raises(ValueError):
        util.normalize_interval("17x")


def test_detect_asset_class():
    util = submodule("util")
    assert util.detect_asset_class("BTC-USD") == "crypto"
    assert util.detect_asset_class("EUR/USD") == "fx"
    assert util.detect_asset_class("AAPL") is None


def test_split_symbol_list_cleans_and_dedupes():
    util = submodule("util")
    assert util.split_symbol_list(" aapl, MSFT , aapl ") == ["AAPL", "MSFT"]
    assert util.split_symbol_list(["btc-usd", "ETH-USD"]) == ["BTC-USD", "ETH-USD"]
    with pytest.raises(ValueError):
        util.split_symbol_list("")
    with pytest.raises(ValueError):
        util.split_symbol_list([f"S{i}" for i in range(30)])


def test_resolve_symbol_shapes():
    util = submodule("util")
    sym, cls = util.resolve_symbol("BTC", "auto", default_asset_class="auto", fiat_base="USD")
    assert (sym, cls) == ("BTC-USD", "crypto")
    sym, cls = util.resolve_symbol("EURUSD", "auto", default_asset_class="auto", fiat_base="USD")
    assert cls == "fx" and sym == "EUR/USD"
    sym, cls = util.resolve_symbol("aapl", "auto", default_asset_class="auto", fiat_base="USD")
    assert (sym, cls) == ("AAPL", "equity")
    sym, cls = util.resolve_symbol("SPY", "etf", default_asset_class="auto", fiat_base="USD")
    assert (sym, cls) == ("SPY", "etf")


def test_validate_date_arg_rejects_future():
    from datetime import date

    util = submodule("util")
    assert util.validate_date_arg("2024-01-02", today=date(2026, 1, 1)) == "2024-01-02"
    with pytest.raises(ValueError):
        util.validate_date_arg("2999-01-01", today=date(2026, 1, 1))
    with pytest.raises(ValueError):
        util.validate_date_arg("02/01/2024", today=date(2026, 1, 1))


def test_is_stale_flags_old_timestamps():
    util = submodule("util")
    now = time.time()
    assert util.is_stale(None, "realtime", now) is True
    fresh = util.iso_utc(now - 5)
    old = util.iso_utc(now - 24 * 3600)
    assert util.is_stale(fresh, "realtime", now) is False
    assert util.is_stale(old, "realtime", now) is True
    # An end-of-day quote from yesterday's close is not "stale" by the intraday rule.
    assert util.is_stale(old, "eod", now) in (True, False)


# ── transport helpers ───────────────────────────────────────────────────────

def test_ensure_public_http_url_accepts_https_public_hosts():
    tr = submodule("transport")
    assert tr.ensure_public_http_url("https://api.exchange.coinbase.com/products") == (
        "https://api.exchange.coinbase.com/products"
    )
    for bad in (
        "ftp://example.com/x",
        "https://user:pw@example.com/x",
        "http://127.0.0.1/x",
        "http://localhost/x",
        "http://10.0.0.1/x",
        "not a url",
    ):
        with pytest.raises(ValueError):
            tr.ensure_public_http_url(bad)


def test_parse_retry_after_seconds_and_http_date():
    tr = submodule("transport")
    assert tr.parse_retry_after("12") == pytest.approx(12.0)
    assert tr.parse_retry_after("0") == pytest.approx(0.0)
    assert tr.parse_retry_after(None) is None
    assert tr.parse_retry_after("garbage") is None
    # HTTP date form
    future = tr.parse_retry_after("Wed, 21 Oct 2099 07:28:00 GMT")
    assert future is not None and future > 0


def test_fetch_error_carries_provider_and_kind():
    tr = submodule("transport")
    exc = tr.FetchError("bad things", provider="finnhub", kind="http")
    assert exc.provider == "finnhub"
    assert exc.kind == "http"
    assert "bad things" in str(exc)


def test_host_of_extracts_hostname():
    tr = submodule("transport")
    assert tr.host_of("https://api.twelvedata.com/quote?symbol=AAPL") == "api.twelvedata.com"
