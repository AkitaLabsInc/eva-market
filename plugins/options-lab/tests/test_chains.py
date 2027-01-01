"""Offline tests for symbol parsing and provider payload parsers (chains.py)."""

from __future__ import annotations

import pytest
from conftest import fixture_json, fixture_text, submodule

from hermes_sdk import HttpResponse  # noqa: F401  (documents the test transport)


@pytest.fixture(scope="module")
def chains():
    return submodule("chains")


# ── symbol normalisation / OCC parsing ──────────────────────────────────────


def test_normalize_us_and_crypto_symbols(chains):
    aapl = chains.normalize_request_symbol(" aapl ")
    assert aapl["symbol"] == "AAPL" and aapl["cboe_symbol"] == "AAPL"
    assert aapl["crypto_currency"] is None and aapl["kind_guess"] == "equity"

    for raw in ("SPX", "^SPX", "_SPX", "spx"):
        req = chains.normalize_request_symbol(raw)
        assert req["symbol"] == "SPX"
        assert req["cboe_symbol"] == "_SPX"
        assert req["kind_guess"] == "index"

    for raw in ("BTC", "btc", "BTC-USD", "BTCUSD", "BTC/USD", "BTC-USDT"):
        req = chains.normalize_request_symbol(raw)
        assert req["symbol"] == "BTC"
        assert req["crypto_currency"] == "BTC"
        assert req["cboe_symbol"] is None
        assert req["kind_guess"] == "crypto"

    eth = chains.normalize_request_symbol("ETH-USD")
    assert eth["crypto_currency"] == "ETH" and eth["symbol"] == "ETH"
    usdc = chains.normalize_request_symbol("USDC")
    assert usdc["crypto_currency"] == "USDC"

    with pytest.raises(ValueError):
        chains.normalize_request_symbol("  ")
    with pytest.raises(ValueError):
        chains.normalize_request_symbol("AAPL;DROP TABLE")
    with pytest.raises(ValueError):
        chains.normalize_request_symbol(123)  # type: ignore[arg-type]


def test_parse_occ_symbol(chains):
    parsed = chains.parse_occ_symbol("AAPL270115C00335000")
    assert parsed == {"root": "AAPL", "expiry": "2027-01-15", "type": "call", "strike": 335.0}
    parsed = chains.parse_occ_symbol("SPXW270113P07175000")
    assert parsed == {"root": "SPXW", "expiry": "2027-01-13", "type": "put", "strike": 7175.0}
    for bad in ("", "NOT_AN_OCC", "AAPL271332C00335000", "AAPL270115X00335000", "AAPL270115C00000000"):
        assert chains.parse_occ_symbol(bad) is None


# ── CBOE ────────────────────────────────────────────────────────────────────


def test_parse_cboe_aapl_fixture(chains):
    request = chains.normalize_request_symbol("AAPL")
    chain = chains.parse_cboe_chain(
        fixture_json("cboe_aapl_20261231.json"), request, fetched_at="2026-12-31T21:55:00Z"
    )
    assert chain["symbol"] == "AAPL"
    assert chain["underlying"] == "AAPL"
    assert chain["underlying_price"] == pytest.approx(336.63)
    assert chain["asset_class"] == "equity"
    assert chain["source"] == "cboe"
    assert chain["delay"] == "delayed"
    assert chain["delay_minutes"] == 15
    assert chain["as_of"] == "2026-12-31T21:52:45Z"
    assert chain["premium_currency"] == "USD"
    assert chain["underlying_iv30"] == pytest.approx(0.26128)
    assert len(chain["records"]) == 134
    assert chain["skipped"] == 0
    assert chain["notes"]

    rec = next(r for r in chain["records"] if r["symbol"] == "AAPL270115C00335000")
    assert rec["type"] == "call"
    assert rec["expiry"] == "2027-01-15"
    assert rec["strike"] == 335.0
    assert rec["iv"] == pytest.approx(0.2336)
    assert rec["bid"] == 7.75 and rec["ask"] == 8.1
    assert rec["volume"] == 918 and rec["open_interest"] == 10087
    assert rec["provider_greeks"]["delta"] == pytest.approx(0.5825)
    assert rec["provider_greeks"]["theta"] == pytest.approx(-0.2136)
    assert rec["last"] == 8.25

    zero_iv = next(r for r in chain["records"] if r["symbol"] == "AAPL261231C00330000")
    assert zero_iv["iv"] is None  # Cboe iv 0.0 means no usable IV
    zero_greeks = next(r for r in chain["records"] if r["symbol"] == "AAPL270115C00335000")
    assert zero_greeks["iv"] == pytest.approx(0.2336)


def test_parse_cboe_spx_index_fixture(chains):
    request = chains.normalize_request_symbol("^SPX")
    chain = chains.parse_cboe_chain(
        fixture_json("cboe_spx_20261231.json"), request, fetched_at="2026-12-31T21:55:00Z"
    )
    assert chain["symbol"] == "SPX"
    assert chain["provider_symbol"] == "_SPX"
    assert chain["underlying"] == "^SPX"
    assert chain["underlying_price"] == pytest.approx(7265.6099)
    assert chain["asset_class"] == "index"
    assert chain["underlying_iv30"] == pytest.approx(0.14181)
    roots = {r["root"] for r in chain["records"]}
    assert roots == {"SPX", "SPXW"}
    assert len(chain["records"]) == 70


def test_cboe_shape_errors_and_timestamp_fallback(chains):
    request = chains.normalize_request_symbol("AAPL")
    with pytest.raises(chains.OptionsError) as excinfo:
        chains.parse_cboe_chain({"timestamp": "2026-12-31 21:52:45"}, request, fetched_at="X")
    assert excinfo.value.reason == "parse"
    with pytest.raises(chains.OptionsError):
        chains.parse_cboe_chain(
            {"data": {"symbol": "AAPL", "current_price": 0, "options": []}}, request, fetched_at="X"
        )
    payload = fixture_json("cboe_aapl_20261231.json")
    payload.pop("timestamp")
    chain = chains.parse_cboe_chain(payload, request, fetched_at="2026-12-31T21:55:00Z")
    assert chain["as_of"] == "2026-12-31T21:55:00Z"


def test_cboe_synthetic_edge_fixture(chains):
    request = chains.normalize_request_symbol("TEST")
    chain = chains.parse_cboe_chain(
        fixture_json("synthetic_edge_cboe.json"), request, fetched_at="2026-12-31T21:55:00Z"
    )
    assert chain["skipped"] == 1
    assert len(chain["records"]) == 7
    assert any("1 option rows" in note for note in chain["notes"])
    null_row = [r for r in chain["records"] if r["bid"] is None]
    assert len(null_row) == 1
    assert null_row[0]["iv"] is None and null_row[0]["provider_greeks"]["delta"] is None
    zero_row = next(r for r in chain["records"] if r["symbol"] == "TEST270115C00105000")
    assert zero_row["iv"] is None and zero_row["bid"] == 0.0 and zero_row["ask"] == 0.0


# ── Deribit ─────────────────────────────────────────────────────────────────


def test_parse_deribit_btc_fixture(chains):
    request = chains.normalize_request_symbol("BTC")
    chain = chains.parse_deribit_chain(
        fixture_json("deribit_book_btc_20261231.json"),
        fixture_json("deribit_instruments_btc_20261231.json"),
        "BTC",
        request,
        fetched_at="2026-12-31T21:55:00Z",
    )
    assert chain["symbol"] == "BTC"
    assert chain["underlying"] == "BTC"
    assert chain["premium_currency"] == "BTC"
    assert chain["asset_class"] == "crypto"
    assert chain["source"] == "deribit"
    assert chain["delay"] == "realtime"
    assert chain["delay_minutes"] is None
    assert chain["as_of"] == "2026-12-31T21:53:24Z"  # from usIn microseconds
    assert chain["underlying_price"] == pytest.approx(49454.27)
    assert len(chain["records"]) == 72
    assert chain["skipped"] == 0
    rec = next(r for r in chain["records"] if r["symbol"] == "BTC-15JAN27-48000-C")
    assert rec["type"] == "call" and rec["expiry"] == "2027-01-15" and rec["strike"] == 48000.0
    assert rec["iv"] == pytest.approx(0.5785)  # mark_iv 57.85 percent -> decimal
    assert rec["bid"] == 0.0605 and rec["ask"] == 0.062
    assert rec["open_interest"] == 9.5 and rec["volume"] == 0.3
    assert rec["provider_greeks"] == {}
    assert rec["contract_size"] == 1.0
    assert rec["underlying_price"] == pytest.approx(49454.27)
    assert any("EUR is not an option currency" in note for note in chain["notes"])


def test_parse_deribit_without_instruments_falls_back_to_names(chains):
    request = chains.normalize_request_symbol("ETH")
    book = fixture_json("deribit_book_btc_20261231.json")
    chain = chains.parse_deribit_chain(
        book, None, "ETH", request, fetched_at="2026-12-31T21:55:00Z",
        instrument_error="instruments unavailable (test)",
    )
    assert len(chain["records"]) == 72
    rec = chain["records"][0]
    assert rec["contract_size"] is None
    assert rec["strike"] > 0
    assert rec["type"] in ("call", "put")
    assert any("instruments metadata was unavailable" in note for note in chain["notes"])


def test_deribit_error_fixtures(chains):
    request = chains.normalize_request_symbol("EUR")
    error_payload = fixture_json("deribit_error_invalid_currency.json")
    with pytest.raises(chains.OptionsError) as excinfo:
        chains.parse_deribit_chain(error_payload, None, "EUR", request, fetched_at="X")
    assert "invalid currency" in str(excinfo.value)
    assert excinfo.value.reason == "unavailable"

    empty = {"jsonrpc": "2.0", "result": [], "usIn": 1}
    with pytest.raises(chains.OptionsError) as missing:
        chains.parse_deribit_chain(empty, None, "USDT", request, fetched_at="X")
    assert missing.value.reason == "no_data"
    with pytest.raises(chains.OptionsError):
        chains.parse_deribit_chain({"result": "nope"}, None, "BTC", request, fetched_at="X")


# ── marketdata.app ──────────────────────────────────────────────────────────


def test_parse_marketdata_fixture(chains):
    request = chains.normalize_request_symbol("AAPL")
    chain = chains.parse_marketdata_chain(
        fixture_json("marketdata_aapl_chain_20261231.json"), request, fetched_at="2026-12-31T21:55:00Z"
    )
    assert chain["symbol"] == "AAPL"
    assert chain["underlying"] == "AAPL"
    assert chain["underlying_price"] == pytest.approx(339.75)
    assert chain["asset_class"] == "equity"
    assert chain["source"] == "marketdata"
    assert chain["delay"] == "eod"
    assert chain["as_of"] == "2026-12-30T21:00:00Z"
    assert len(chain["records"]) == 44
    assert chain["skipped"] == 0
    rec = next(r for r in chain["records"] if r["symbol"] == "AAPL270115C00335000")
    assert rec["strike"] == 335.0 and rec["type"] == "call"
    assert rec["expiry"] == "2027-01-15"
    assert rec["iv"] == pytest.approx(0.2414)
    assert rec["bid"] == 9.4 and rec["ask"] == 10.15
    assert rec["provider_greeks"]["delta"] == pytest.approx(0.6332)
    assert rec["provider_greeks"]["rho"] is None  # provider omits rho
    assert rec["in_the_money"] is True
    assert chain["notes"]


def test_marketdata_error_payload(chains):
    request = chains.normalize_request_symbol("AAPL")
    with pytest.raises(chains.OptionsError) as excinfo:
        chains.parse_marketdata_chain({"s": "error", "errmsg": "unauthorized"}, request, fetched_at="X")
    assert "unauthorized" in str(excinfo.value)
    with pytest.raises(chains.OptionsError):
        chains.parse_marketdata_chain({"s": "ok"}, request, fetched_at="X")
    with pytest.raises(chains.OptionsError):
        chains.parse_marketdata_chain({"s": "ok", "optionSymbol": [], "expiration": []}, request, fetched_at="X")
