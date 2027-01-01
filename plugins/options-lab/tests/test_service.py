"""Offline service tests: chains, cache/fallback, summary/IV rank, greeks, screener, unusual."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import (
    CLOCK,
    MARKETDATA_KEY,
    DenyReadPolicy,
    DenyWritePolicy,
    FakeHttp,
    cboe_route,
    deribit_book_route,
    deribit_instruments_route,
    deribit_routes,
    edge_route,
    fixture_json,
    json_response,
    marketdata_route,
    submodule,
)

from hermes_sdk import HttpError

AS_OF = datetime(2026, 12, 31, 21, 55, 0, tzinfo=timezone.utc)
OCC_RE = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")


@pytest.fixture(scope="module")
def service_mod():
    return submodule("service")


def _aapl_raw_rows():
    """Raw fixture option rows that are unexpired at the fixture clock, with parsed fields."""
    payload = fixture_json("cboe_aapl_20261231.json")
    rows = []
    for item in payload["data"]["options"]:
        match = OCC_RE.match(item["option"])
        if not match:
            continue
        yy, mm, dd = match.group(2)[:2], match.group(2)[2:4], match.group(2)[4:6]
        expiry = date(2000 + int(yy), int(mm), int(dd))
        rows.append(
            {
                "symbol": item["option"],
                "expiry": expiry.isoformat(),
                "expiry_date": expiry,
                "root": match.group(1),
                "type": "call" if match.group(3) == "C" else "put",
                "strike": int(match.group(4)) / 1000.0,
                "raw": item,
            }
        )
    return rows


# ── helpers / math ──────────────────────────────────────────────────────────


def test_max_pain_helper(service_mod):
    rows = [
        {"strike": 90.0, "type": "call", "open_interest": 0},
        {"strike": 90.0, "type": "put", "open_interest": 0},
        {"strike": 100.0, "type": "call", "open_interest": 100},
        {"strike": 100.0, "type": "put", "open_interest": 100},
        {"strike": 110.0, "type": "call", "open_interest": 0},
        {"strike": 110.0, "type": "put", "open_interest": 0},
    ]
    assert service_mod.max_pain_for_rows(rows, 103.0) == 100
    assert service_mod.max_pain_for_rows([], 100.0) is None
    assert service_mod.max_pain_for_rows(
        [{"strike": 100.0, "type": "call", "open_interest": 0}], 100.0
    ) is None


def test_atm_iv_helper(service_mod):
    rows = [
        {"strike": 95.0, "type": "call", "iv": 0.30},
        {"strike": 95.0, "type": "put", "iv": 0.32},
        {"strike": 100.0, "type": "call", "iv": 0.20},
        {"strike": 105.0, "type": "put", "iv": 0.40},
    ]
    atm = service_mod.atm_iv_for_rows(rows, 101.0)
    assert atm["strike"] == 100
    assert atm["iv"] == pytest.approx(0.20)
    assert atm["source"] == "call"
    assert atm["method"] == "nearest_strike_to_spot"
    both = service_mod.atm_iv_for_rows(
        [
            {"strike": 100.0, "type": "call", "iv": 0.20},
            {"strike": 100.0, "type": "put", "iv": 0.24},
        ],
        99.5,
    )
    assert both["iv"] == pytest.approx(0.22) and both["source"] == "call+put"
    assert service_mod.atm_iv_for_rows([], 100.0) is None
    assert service_mod.atm_iv_for_rows([{"strike": 1, "type": "put", "iv": None}], 100.0) is None


# ── options_chain ───────────────────────────────────────────────────────────


def test_chain_rows_filters_and_pagination(build_service):
    service, http, fake = build_service([cboe_route("AAPL")])
    first = service.chain("AAPL")
    assert first["source"] == "cboe" and first["delay"] == "delayed"
    assert first["delay_minutes"] == 15
    assert first["as_of"] == "2026-12-31T21:52:45Z"
    assert first["fetched_at"] == "2026-12-31T21:55:00Z"
    assert first["stale"] is False and first["fallback"] is False
    assert first["count"] == 134 and first["returned"] == 50
    assert first["has_more"] is True and first["next_offset"] == 50
    assert first["contracts_total"] == 134
    assert first["expiries_available"] == ["2026-12-31", "2027-01-15", "2027-01-22", "2027-02-19", "2027-05-21"]
    assert "not investment advice" in " ".join(first["notes"])

    second = service.chain("AAPL", offset=50, limit=50)
    assert second["returned"] == 50 and second["offset"] == 50 and second["next_offset"] == 100
    last = service.chain("AAPL", offset=130, limit=50)
    assert last["returned"] == 4 and last["has_more"] is False and last["next_offset"] is None
    # Same cached chain was reused: one HTTP call in total.
    assert http.count("/options/AAPL.json") == 1

    calls = service.chain("AAPL", expiry="2027-01-15", option_type="call")
    assert calls["count"] == 26
    assert all(r["type"] == "call" and r["expiry"] == "2027-01-15" for r in calls["rows"])
    narrowed = service.chain("AAPL", min_strike=325, max_strike=345, min_dte=15, max_dte=22)
    assert narrowed["count"] > 0
    assert all(325 <= r["strike"] <= 345 and 15 <= r["dte"] <= 22 for r in narrowed["rows"])
    liquid = service.chain("AAPL", min_open_interest=10000, min_volume=1000)
    assert all(r["open_interest"] >= 10000 and r["volume"] >= 1000 for r in liquid["rows"])
    looks = service.chain("AAPL", min_volume=10_000_000)
    assert looks["count"] == 0 and looks["rows"] == []

    # Row shape: one known live AAPL 335 call from Cboe.
    row = next(
        r for r in service.chain("AAPL", expiry="2027-01-15", option_type="call", limit=200)["rows"]
        if r["symbol"] == "AAPL270115C00335000"
    )
    assert row["strike"] == 335 and row["dte"] == 15
    assert row["bid"] == 7.75 and row["ask"] == 8.1 and row["mid"] == pytest.approx(7.925)
    assert row["iv"] == pytest.approx(0.2336) and row["iv_percent"] == 23.36
    assert row["delta"] == pytest.approx(0.5825) and row["greeks_source"] == "provider"
    assert row["volume"] == 918 and row["open_interest"] == 10087
    assert row["premium_currency"] == "USD"
    assert row["in_the_money"] is True
    assert row["last"] == 8.25


def test_chain_unknown_expiry_and_argument_validation(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    missing = service.chain("AAPL", expiry="2028-12-31")
    assert missing["count"] == 0 and missing["rows"] == []
    assert any("available expiries" in note for note in missing["notes"])
    with pytest.raises(ValueError) as excinfo:
        service.chain("AAPL", expiry="2027-1-5")
    assert "YYYY-MM-DD" in str(excinfo.value)
    with pytest.raises(ValueError):
        service.chain("AAPL", option_type="straddle")
    with pytest.raises(ValueError):
        service.chain("AAPL", limit=0)
    with pytest.raises(ValueError):
        service.chain("AAPL", offset=-1)
    with pytest.raises(ValueError):
        service.chain("AAPL", min_strike=100, max_strike=90)


def test_chain_clamps_limit_to_max_rows(build_service):
    service, _, _ = build_service([cboe_route("AAPL")], settings={"max_rows": 10})
    result = service.chain("AAPL", limit=50)
    assert result["limit"] == 10 and result["returned"] == 10
    assert any("clamped" in note for note in result["notes"])


def test_chain_excludes_expired_contracts(build_service):
    service, _, _ = build_service([edge_route()])
    result = service.chain("TEST", limit=100, min_open_interest=0, min_volume=0)
    assert "2020-12-31" not in result["expiries_available"]
    assert result["expiries_available"] == ["2027-01-15"]
    assert result["contracts_total"] == 6  # 7 parseable rows minus the expired 2020 contract
    assert any("1 expired contracts" in note for note in result["notes"])
    assert all(r["dte"] >= 0 and r["expiry"] != "2020-12-31" for r in result["rows"])
    summary = service.summary("TEST")
    assert summary["expiry_count"] == 1 and summary["contracts_total"] == 6
    assert any("expired contracts" in note for note in summary["notes"])


def test_chain_index_symbol_and_lookup(build_service):
    service, http, _ = build_service([cboe_route("_SPX", "cboe_spx_20261231.json")])
    chain = service.chain("^SPX", option_type="call", limit=100)
    assert chain["symbol"] == "SPX" and chain["underlying"] == "^SPX"
    assert chain["asset_class"] == "index" and chain["underlying_price"] == pytest.approx(7265.6099)
    assert chain["count"] == len([r for r in chain["rows"] if r["type"] == "call"])
    assert "options/_SPX.json" in http.urls()[0]


def test_chain_cache_hit_and_ttl_refetch(build_service):
    now = [CLOCK]
    http = FakeHttp([cboe_route("AAPL")])
    service, http, _ = build_service(http=http, clock=lambda: now[0])
    first = service.chain("AAPL", limit=5)
    assert http.count("/options/AAPL.json") == 1 and first["stale"] is False
    # Still inside the 120 s TTL.
    now[0] += 60
    second = service.chain("AAPL", limit=5)
    assert http.count("/options/AAPL.json") == 1 and second["stale"] is False
    # After TTL, a successful refetch replaces the cache.
    now[0] += 120
    third = service.chain("AAPL", limit=5)
    assert http.count("/options/AAPL.json") == 2 and third["stale"] is False
    assert third["fetched_at"] != first["fetched_at"]


def test_chain_stale_cache_fallback_after_provider_failure(build_service):
    now = [CLOCK]
    http = FakeHttp([cboe_route("AAPL")])
    service, http, _ = build_service(http=http, clock=lambda: now[0])
    first = service.chain("AAPL", limit=5)
    now[0] += 500
    http.routes = [cboe_route("AAPL", None, status=503)]
    stale = service.chain("AAPL", limit=5)
    assert stale["stale"] is True
    assert "showing the cached snapshot" in stale["stale_note"]
    assert stale["fetched_at"] == first["fetched_at"]
    assert stale["returned"] == 5


def service_mod_error():
    return submodule("service").OptionsError


def test_chain_provider_failure_without_fallback(build_service):
    service, http, _ = build_service([cboe_route("AAPL", None, status=503)])
    with pytest.raises(service_mod_error()) as excinfo:
        service.chain("AAPL")
    assert "Could not fetch an option chain for AAPL" in str(excinfo.value)
    assert "Cboe" in str(excinfo.value)
    assert excinfo.value.reason == "unavailable"
    assert http.count("marketdata.app") == 0


def test_marketdata_fallback_and_optional_key(build_service):
    routes = [cboe_route("AAPL", None, status=503), marketdata_route("AAPL")]
    service, http, _ = build_service(routes, secrets={MARKETDATA_KEY: "sk-test-key"})
    result = service.chain("AAPL", limit=200)
    assert result["source"] == "marketdata" and result["fallback"] is True
    assert result["delay"] == "eod" and result["as_of"] == "2026-12-30T21:00:00Z"
    assert result["returned"] == 44
    assert any("Cboe" in note and "unavailable" in note for note in result["notes"])
    assert "token=sk-test-key" in http.urls()[1]
    assert "token=sk-test-key" not in http.urls()[0]
    assert "sk-test-key" not in json.dumps(result)

    row = next(r for r in result["rows"] if r["symbol"] == "AAPL270115C00335000")
    assert row["greeks_source"] == "mixed"  # provider delta/gamma/theta/vega + computed rho
    assert row["delta"] == pytest.approx(0.6332)
    assert row["rho"] is not None and row["rho"] > 0
    assert row["iv"] == pytest.approx(0.2414)

    # Explicit provider without the key gives a clear tool error, no network call.
    no_key, http2, _ = build_service([marketdata_route("AAPL")])
    with pytest.raises(service_mod_error()) as excinfo:
        no_key.chain("AAPL", provider="marketdata")
    assert MARKETDATA_KEY in str(excinfo.value)
    assert excinfo.value.reason == "missing_api_key"
    assert http2.requests == []


def test_marketdata_error_redacts_key(build_service):
    routes = [
        ("GET", "/v1/options/chain/AAPL/", json_response({"s": "error", "errmsg": "bad token sk-secret"}, 401)),
    ]
    service, _, _ = build_service(routes, secrets={MARKETDATA_KEY: "sk-secret"})
    with pytest.raises(service_mod_error()) as excinfo:
        service.chain("AAPL", provider="marketdata")
    assert "sk-secret" not in str(excinfo.value)
    assert "rejected" in str(excinfo.value) or "unauthorized" in str(excinfo.value)


def test_deribit_chain_and_computed_greeks(build_service):
    service, http, _ = build_service(deribit_routes("BTC"))
    result = service.chain("BTC-USD", limit=100)
    assert result["symbol"] == "BTC" and result["source"] == "deribit"
    assert result["delay"] == "realtime" and result["delay_minutes"] is None
    assert result["as_of"] == "2026-12-31T21:53:24Z"
    assert result["premium_currency"] == "BTC"
    assert result["underlying_price"] == pytest.approx(49454.27)
    assert result["returned"] == 72
    assert http.count("get_book_summary_by_currency?currency=BTC") == 1
    assert http.count("get_instruments?currency=BTC") == 1
    row = next(r for r in result["rows"] if r["symbol"] == "BTC-15JAN27-48000-C")
    assert row["greeks_source"] == "computed"
    assert row["iv"] == pytest.approx(0.5785)
    assert 0.0 < row["delta"] < 1.0
    assert row["gamma"] > 0 and row["vega"] > 0 and row["theta"] < 0
    assert row["rho"] > 0  # rho is still positive at a zero interest rate
    assert row["premium_currency"] == "BTC"
    assert row["contract_size"] == 1.0
    assert row["in_the_money"] is True  # spot 49454 > 48000 call strike
    put = next(r for r in result["rows"] if r["symbol"] == "BTC-15JAN27-48000-P")
    assert -1.0 < put["delta"] < 0.0
    assert put["rho"] < 0
    assert put["in_the_money"] is False
    assert any("EUR is not an option currency" in note for note in result["notes"])

    # Instruments metadata failure is tolerated (names are parsed instead).
    service2, http2, _ = build_service([deribit_book_route("BTC")])
    fallback = service2.chain("BTC", limit=5)
    assert fallback["returned"] == 5
    assert any("instruments metadata was unavailable" in note for note in fallback["notes"])
    assert http2.count("get_instruments?currency=BTC") == 1


def test_deribit_errors_and_provider_validation(build_service):
    error_payload = fixture_json("deribit_error_invalid_currency.json")
    routes = [("GET", "get_book_summary_by_currency?currency=USDC", json_response(error_payload))]
    service, _, _ = build_service(routes)
    with pytest.raises(service_mod_error()) as excinfo:
        service.chain("USDC")
    assert "invalid currency" in str(excinfo.value)

    service2, _, _ = build_service([])
    with pytest.raises(ValueError):
        service2.chain("AAPL", provider="deribit")
    with pytest.raises(ValueError):
        service2.chain("BTC", provider="cboe")
    with pytest.raises(ValueError):
        service2.chain("AAPL", provider="bogus")


def test_http_layers_error_messages(build_service):
    service, _, _ = build_service(
        [("GET", "/options/AAPL.json", HttpError("blocked by policy", reason="refused"))]
    )
    with pytest.raises(service_mod_error()) as excinfo:
        service.chain("AAPL")
    assert "blocked by policy" in str(excinfo.value)
    assert excinfo.value.reason == "blocked"


# ── options_summary ─────────────────────────────────────────────────────────


def test_summary_totals_expiries_max_pain_and_atm(build_service):
    service, http, _ = build_service([cboe_route("AAPL")])
    result = service.summary("AAPL")
    assert result["source"] == "cboe" and result["delay"] == "delayed"
    assert result["underlying_price"] == pytest.approx(336.63)
    assert result["underlying_iv30"] == pytest.approx(0.26128)
    assert result["expiry_count"] == 5 and result["contracts_total"] == 134
    assert [e["expiry"] for e in result["expiries"]] == [
        "2026-12-31", "2027-01-15", "2027-01-22", "2027-02-19", "2027-05-21",
    ]
    assert [e["dte"] for e in result["expiries"]] == [0, 15, 22, 50, 141]

    # Totals equal the sum of expiry blocks and match raw fixture sums.
    raw_rows = _aapl_raw_rows()
    expected_volume = sum(r["raw"]["volume"] or 0 for r in raw_rows)
    expected_oi = sum(r["raw"]["open_interest"] or 0 for r in raw_rows)
    assert result["totals"]["volume"] == expected_volume
    assert result["totals"]["open_interest"] == expected_oi
    assert result["totals"]["volume"] == sum(e["volume"] for e in result["expiries"])
    assert result["totals"]["open_interest"] == sum(e["open_interest"] for e in result["expiries"])
    assert result["totals"]["put_call_volume_ratio"] == pytest.approx(
        result["totals"]["put_volume"] / result["totals"]["call_volume"], abs=1e-4
    )
    assert result["totals"]["put_call_oi_ratio"] == pytest.approx(
        result["totals"]["put_open_interest"] / result["totals"]["call_open_interest"], abs=1e-4
    )

    jan = next(e for e in result["expiries"] if e["expiry"] == "2027-01-15")
    assert jan["contracts"] == 52
    assert jan["max_pain"] in {r["strike"] for r in raw_rows if r["expiry"] == "2027-01-15"}
    assert jan["max_pain"] == 320
    assert jan["atm_iv"]["strike"] == 337.5
    assert jan["atm_iv"]["source"] == "call+put"
    assert jan["atm_iv"]["iv_percent"] == pytest.approx(23.06, abs=0.01)
    # Check ATM IV against the raw Cboe IVs at that strike.
    c_row = next(
        r["raw"] for r in raw_rows
        if r["expiry"] == "2027-01-15" and r["strike"] == 337.5 and r["type"] == "call"
    )
    p_row = next(
        r["raw"] for r in raw_rows
        if r["expiry"] == "2027-01-15" and r["strike"] == 337.5 and r["type"] == "put"
    )
    assert jan["atm_iv"]["iv"] == pytest.approx((c_row["iv"] + p_row["iv"]) / 2, abs=1e-4)

    headline = result["atm_iv"]
    assert headline["expiry"] == "2026-12-31" and headline["dte"] == 0
    assert headline["iv_percent"] == pytest.approx(18.44, abs=0.01)

    # Max pain can be verified by brute force on the raw January open interest.
    jan_rows = [r for r in raw_rows if r["expiry"] == "2027-01-15"]
    strikes = sorted({r["strike"] for r in jan_rows})
    best = None
    best_pay = None
    for k in strikes:
        pay = 0.0
        for r in jan_rows:
            if r["type"] == "call":
                pay += (r["raw"]["open_interest"] or 0) * max(k - r["strike"], 0)
            else:
                pay += (r["raw"]["open_interest"] or 0) * max(r["strike"] - k, 0)
        if best_pay is None or pay < best_pay - 1e-9:
            best, best_pay = k, pay
    assert jan["max_pain"] == best


def test_summary_expiry_filter_and_errors(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    single = service.summary("AAPL", expiry="2027-01-15")
    assert single["expiry_filter"] == "2027-01-15"
    assert single["expiry_count"] == 1 and single["expiries"][0]["expiry"] == "2027-01-15"
    assert single["contracts_total"] == 52
    with pytest.raises(service_mod_error()) as excinfo:
        service.summary("AAPL", expiry="2028-12-31")
    assert excinfo.value.reason == "no_data"
    with pytest.raises(ValueError):
        service.summary("AAPL", expiry="nope")


def test_summary_iv_rank_accumulates_from_snapshots(build_service):
    service, _, fake = build_service([cboe_route("AAPL")])
    first = service.summary("AAPL")
    rank = first["iv_rank"]
    assert rank["status"] == "insufficient_history"
    assert rank["value"] is None and rank["percentile"] is None
    assert rank["samples"] == 1 and rank["min_samples"] == 20 and rank["needed"] == 19
    assert first["snapshot"] == {"recorded": True, "obs_date": "2026-12-31", "reason": None}
    assert "not exchange-provided" in rank["note"]

    # Repeating the same day does not create a second daily sample.
    again = service.summary("AAPL")
    assert again["iv_rank"]["samples"] == 1

    # Seed 19 prior days in the plugin's own history table.
    today = date(2026, 12, 31)
    seeded = {}
    for offset in range(19, 0, -1):
        day = (today - timedelta(days=offset)).isoformat()
        value = 0.10 + 0.01 * (19 - offset)
        service.store.record_snapshot("AAPL", "cboe", day, value, 330.0)
        seeded[day] = value
    result = service.summary("AAPL")
    rank = result["iv_rank"]
    current = rank["current_atm_iv"]
    all_values = list(seeded.values()) + [current]
    expected_rank = (current - min(all_values)) / (max(all_values) - min(all_values)) * 100
    expected_pct = sum(1 for v in all_values if v <= current + 1e-12) / len(all_values) * 100
    assert rank["status"] == "ok"
    assert rank["samples"] == 20
    assert rank["needed"] == 0
    assert rank["value"] == pytest.approx(expected_rank, abs=0.01)
    assert rank["percentile"] == pytest.approx(expected_pct, abs=0.01)
    assert rank["history_start"] == min(seeded)
    assert rank["history_end"] == "2026-12-31"
    assert rank["low"] == pytest.approx(min(all_values), abs=1e-6)
    assert rank["high"] == pytest.approx(max(all_values), abs=1e-6)
    assert "IV rank = " in rank["note"]

    # A different source keeps its own history (no mixing between Cboe and marketdata).
    service_md, _, fake_md = build_service(
        [marketdata_route("AAPL")], secrets={MARKETDATA_KEY: "k"}
    )
    md_result = service_md.summary("AAPL", provider="marketdata")
    assert md_result["iv_rank"]["samples"] == 1
    assert md_result["iv_rank"]["status"] == "insufficient_history"
    assert md_result["snapshot"]["obs_date"] == "2026-12-30"
    assert md_result["source"] == "marketdata"


def test_summary_iv_rank_when_storage_denied(build_service):
    service, _, _ = build_service([cboe_route("AAPL")], policy=DenyWritePolicy())
    result = service.summary("AAPL")
    assert result["snapshot"]["recorded"] is False
    assert result["snapshot"]["reason"] == "storage_denied_or_unavailable"
    rank = result["iv_rank"]
    assert rank["status"] == "insufficient_history"
    assert rank["samples"] == 1  # today's observation still counts in the calculation
    assert "not exchange-provided" in rank["note"]

    service2, _, _ = build_service([cboe_route("AAPL")], policy=DenyReadPolicy())
    result2 = service2.summary("AAPL")
    assert result2["snapshot"]["recorded"] is False
    assert result2["iv_rank"]["samples"] == 1


def test_summary_crypto(build_service):
    service, _, _ = build_service(deribit_routes("BTC"))
    result = service.summary("BTC")
    assert result["source"] == "deribit" and result["delay"] == "realtime"
    assert result["underlying_price"] == pytest.approx(49454.27)
    expiries = {e["expiry"]: e for e in result["expiries"]}
    assert set(expiries) == {"2027-01-08", "2027-01-15", "2027-01-29", "2027-06-25"}
    jan = expiries["2027-01-15"]
    assert jan["max_pain"] is not None
    assert jan["atm_iv"] is not None
    assert result["iv_rank"]["status"] == "insufficient_history"
    assert result["iv_rank"]["current_atm_iv"] is not None
    assert result["underlying_iv30"] is None
    assert result["snapshot"]["recorded"] is True


# ── options_greeks ──────────────────────────────────────────────────────────


def test_greeks_standalone_volatility(build_service):
    service, http, _ = build_service([])
    bs = submodule("bs")
    result = service.greeks(
        underlying_price=100.0, strike=100.0, option_type="call", dte=365,
        volatility=0.2, risk_free_rate=0.04, dividend_yield=0.0,
    )
    expected = bs.bs_greeks("call", 100.0, 100.0, 1.0, 0.04, 0.2, 0.0)
    assert result["source"] == "black_scholes" and result["delay"] is None
    assert result["fair_value"] == pytest.approx(expected["price"], abs=1e-6)
    assert result["price"] == result["fair_value"]
    assert result["delta"] == pytest.approx(expected["delta"], abs=1e-6)
    assert result["gamma"] == pytest.approx(expected["gamma"], abs=1e-6)
    assert result["theta"] == pytest.approx(expected["theta"], abs=1e-6)
    assert result["vega"] == pytest.approx(expected["vega"], abs=1e-6)
    assert result["rho"] == pytest.approx(expected["rho"], abs=1e-6)
    assert result["time_to_expiry_years"] == pytest.approx(1.0)
    assert result["days_to_expiry"] == 365 and result["expiry"] == "2027-12-31"
    assert result["volatility_used"] == 0.2 and result["volatility_source"] == "user"
    assert result["quoted_price"] is None and result["quoted_source"] is None
    assert result["quoted_vs_fair"]["difference"] is None
    assert result["quoted_vs_fair"]["fair_value_basis"] == "user_volatility"
    assert result["implied_volatility"] is None
    assert result["iv_solution"]["status"] == "not_attempted"
    assert result["iv_solution"]["reason"] == "no_market_price"
    assert result["intrinsic_value"] == 0.0
    assert result["time_value"] == pytest.approx(expected["price"], abs=1e-6)
    assert result["time_value_basis"] == "fair_value"
    assert result["contract"] is None
    assert result["greeks_units"]["theta"] == "per calendar day"
    assert http.requests == []


def test_greeks_standalone_market_price_solves_iv(build_service):
    service, _, _ = build_service([])
    result = service.greeks(
        underlying_price=100.0, strike=100.0, option_type="call", dte=365,
        market_price=12.0, risk_free_rate=0.04,
    )
    assert result["quoted_price"] == 12.0 and result["quoted_source"] == "explicit"
    assert result["implied_volatility"] == pytest.approx(0.2542536, abs=1e-5)
    assert result["implied_volatility_percent"] == pytest.approx(25.43, abs=0.01)
    assert result["iv_solution"]["status"] == "ok"
    assert result["iv_solution"]["source"] == "market_price"
    assert result["iv_solution"]["converged"] is True
    assert result["iv_solution"]["method"] in ("newton", "bisection")
    assert result["volatility_source"] == "solved_from_price"
    assert result["quoted_vs_fair"]["fair_value_basis"] == "solved_iv"
    assert result["fair_value"] == pytest.approx(12.0, abs=1e-6)
    assert result["quoted_vs_fair"]["difference"] == pytest.approx(0.0, abs=1e-5)
    assert any("equals the quote by construction" in note for note in result["notes"])
    # Intrinsic/time value use the quoted price.
    assert result["time_value_basis"] == "quoted"
    assert result["intrinsic_value"] == 0.0 and result["time_value"] == pytest.approx(12.0)


def test_greeks_standalone_quoted_vs_fair_with_user_vol_and_dividend(build_service):
    service, _, _ = build_service([])
    bs = submodule("bs")
    result = service.greeks(
        underlying_price=100.0, strike=95.0, option_type="put", dte=30,
        volatility=0.35, market_price=2.5, dividend_yield=0.02, risk_free_rate=0.03,
    )
    fair = bs.bs_price("put", 100.0, 95.0, 30 / 365.0, 0.03, 0.35, 0.02)
    assert result["fair_value"] == pytest.approx(fair, abs=1e-6)
    assert result["volatility_used"] == 0.35
    assert result["quoted_vs_fair"]["fair_value_basis"] == "user_volatility"
    assert result["quoted_vs_fair"]["difference"] == pytest.approx(2.5 - fair, abs=1e-5)
    assert result["quoted_vs_fair"]["difference_percent"] == pytest.approx((2.5 - fair) / fair * 100, abs=1e-3)
    assert result["intrinsic_value"] == 0.0 and result["time_value"] == pytest.approx(2.5)
    assert result["implied_volatility"] is not None  # solved from market price
    assert result["iv_solution"]["source"] == "market_price"
    # Higher dividend yield lowers a call's fair value.
    call_q = service.greeks(
        underlying_price=100.0, strike=100.0, option_type="call", dte=365,
        volatility=0.2, dividend_yield=0.03,
    )
    call_no_q = service.greeks(
        underlying_price=100.0, strike=100.0, option_type="call", dte=365,
        volatility=0.2, dividend_yield=0.0,
    )
    assert call_q["fair_value"] < call_no_q["fair_value"]


def test_greeks_contract_lookup_cboe(build_service):
    service, http, _ = build_service([cboe_route("AAPL")])
    bs = submodule("bs")
    result = service.greeks(symbol="AAPL", strike=335, option_type="call", expiry="2027-01-15")
    assert result["contract_symbol"] == "AAPL270115C00335000"
    assert result["symbol"] == "AAPL" and result["underlying"] == "AAPL"
    assert result["spot"] == pytest.approx(336.63)
    assert result["quoted_price"] == pytest.approx(7.925)
    assert result["quoted_source"] == "chain_mid"
    assert result["provider_iv"] == pytest.approx(0.2336)
    assert result["volatility_source"] == "provider_iv"
    assert result["volatility_used"] == pytest.approx(0.2336)
    assert result["quoted_vs_fair"]["fair_value_basis"] == "provider_iv"
    t = bs.year_fraction(AS_OF, date(2027, 1, 15), new_york=True)
    fair = bs.bs_price("call", 336.63, 335.0, t, 0.04, 0.2336, 0.0)
    assert result["fair_value"] == pytest.approx(fair, abs=1e-5)
    assert result["quoted_vs_fair"]["difference"] == pytest.approx(7.925 - fair, abs=1e-5)
    assert result["intrinsic_value"] == pytest.approx(1.63)
    assert result["time_value"] == pytest.approx(7.925 - 1.63)
    assert result["implied_volatility"] is not None
    assert result["iv_solution"]["status"] == "ok"
    assert result["contract"]["symbol"] == "AAPL270115C00335000"
    assert result["contract"]["greeks_source"] == "provider"
    assert result["source"] == "cboe" and result["delay"] == "delayed"
    assert result["as_of"] == "2026-12-31T21:52:45Z"
    assert result["stale"] is False
    assert http.count("/options/AAPL.json") == 1


def test_greeks_contract_lookup_multiple_roots_and_missing(build_service):
    service, _, _ = build_service([cboe_route("_SPX", "cboe_spx_20261231.json")])
    result = service.greeks(symbol="SPX", strike=7265, option_type="call", expiry="2027-01-15")
    assert result["contract_symbol"].startswith("SPX270115C")
    assert result["contract_symbol"].endswith("07265000")
    assert result["symbol"] == "SPX" and result["source"] == "cboe"
    assert result["quoted_price"] is not None
    assert any("listed contracts matched" in note for note in result["notes"])
    with pytest.raises(service_mod_error()) as excinfo:
        service.greeks(symbol="SPX", strike=99999, option_type="call", expiry="2027-01-15")
    assert excinfo.value.reason == "not_found"


def test_greeks_contract_lookup_deribit_and_marketdata(build_service):
    service, _, _ = build_service(deribit_routes("BTC"))
    result = service.greeks(symbol="BTC", strike=48000, option_type="put", expiry="2027-01-15")
    assert result["contract_symbol"] == "BTC-15JAN27-48000-P"
    assert result["spot"] == pytest.approx(49454.27)
    assert result["quoted_price"] == pytest.approx((0.0315 + 0.0325) / 2)
    assert result["provider_iv"] == pytest.approx(0.5785)
    assert result["fair_value"] > 0
    assert result["volatility_source"] == "provider_iv"
    # Provider IV is percent-converted decimal; the fair-value model uses r=0, q=0.
    bs = submodule("bs")
    t = bs.year_fraction(AS_OF, date(2027, 1, 15), hour_utc=8)
    fair = bs.bs_price("put", 49454.27, 48000.0, t, 0.0, 0.5785, 0.0)
    assert result["fair_value"] == pytest.approx(fair, abs=1e-4)
    assert result["source"] == "deribit" and result["delay"] == "realtime"

    service_md, _, _ = build_service([marketdata_route("AAPL")], secrets={MARKETDATA_KEY: "k"})
    md = service_md.greeks(
        symbol="AAPL", strike=335, option_type="call", expiry="2027-01-15", provider="marketdata"
    )
    assert md["contract_symbol"] == "AAPL270115C00335000"
    assert md["quoted_price"] == pytest.approx((9.4 + 10.15) / 2)
    assert md["provider_iv"] == pytest.approx(0.2414)
    assert md["source"] == "marketdata" and md["delay"] == "eod"
    assert md["implied_volatility"] is not None


def test_greeks_lookup_with_overrides_and_not_found_by_symbol(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    result = service.greeks(
        symbol="AAPL", strike=335, option_type="call", expiry="2027-01-15", volatility=0.5,
    )
    assert result["volatility_source"] == "user"
    assert result["volatility_used"] == 0.5
    assert result["quoted_price"] == pytest.approx(7.925)
    assert result["fair_value"] > 0
    assert result["quoted_vs_fair"]["fair_value_basis"] == "user_volatility"
    assert result["implied_volatility"] is not None


def test_greeks_validation_errors(build_service):
    service, _, _ = build_service([])
    with pytest.raises(ValueError):
        service.greeks(underlying_price=100, strike=100, option_type="straddle", dte=30, volatility=0.2)
    with pytest.raises(ValueError):
        service.greeks(underlying_price=100, strike=100, option_type="call", volatility=0.2)
    with pytest.raises(ValueError):
        service.greeks(underlying_price=100, strike=0, option_type="call", dte=30, volatility=0.2)
    with pytest.raises(ValueError):
        service.greeks(underlying_price=0, strike=100, option_type="call", dte=30, volatility=0.2)
    with pytest.raises(ValueError):
        service.greeks(strike=100, option_type="call", dte=30, volatility=0.2)
    with pytest.raises(ValueError):
        service.greeks(underlying_price=100, strike=100, option_type="call", expiry="2026-12-01", volatility=0.2)
    with pytest.raises(ValueError):
        service.greeks(
            underlying_price=100, strike=100, option_type="call", expiry="2027-01-15", dte=30, volatility=0.2
        )
    with pytest.raises(ValueError):
        service.greeks(underlying_price=100, strike=100, option_type="call", dte=30, volatility=6.0)
    with pytest.raises(ValueError):
        service.greeks(underlying_price=100, strike=100, option_type="call", dte=30, volatility=0.2, risk_free_rate=0.9)
    with pytest.raises(ValueError):
        service.greeks(underlying_price=100, strike=100, option_type="call", dte=30, volatility=0.2, dividend_yield=-0.1)
    with pytest.raises(service_mod_error()) as excinfo:
        service.greeks(underlying_price=100, strike=100, option_type="call", dte=30)
    assert excinfo.value.reason == "no_volatility"


# ── options_screener ────────────────────────────────────────────────────────


def test_screener_covered_calls_metrics_and_sorting(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    spot = 336.63
    result = service.screener("AAPL")  # defaults: 14-45 DTE, 0.30 ± 0.15, OI 100, vol 10
    assert result["strategy"] == "covered_call"
    assert result["source"] == "cboe" and result["delay"] == "delayed"
    assert result["candidate_count"] > 0
    candidates = result["candidates"]
    assert result["returned"] == len(candidates) == min(result["candidate_count"], 10)
    assert [c["rank"] for c in candidates] == list(range(1, len(candidates) + 1))
    annualized = [c["annualized_static_return"] for c in candidates]
    assert annualized == sorted(annualized, reverse=True)

    for c in candidates:
        assert c["type"] == "call"
        assert 14 <= c["dte"] <= 45
        assert 0.15 <= c["delta"] <= 0.45
        assert c["open_interest"] >= 100 and c["volume"] >= 10
        assert c["bid"] > 0
        assert c["static_return"] == pytest.approx((c["bid"] + c["strike"] - spot) / spot, abs=1e-5)
        assert c["annualized_static_return"] == pytest.approx(c["static_return"] * 365 / c["dte"], abs=1e-4)
        assert c["downside_protection"] == pytest.approx(c["bid"] / spot, abs=1e-6)
        assert c["breakeven"] == pytest.approx(spot - c["bid"], abs=1e-6)
        assert c["otm_percent"] == pytest.approx((c["strike"] - spot) / spot * 100, abs=0.01)
        assert c["premium_per_contract"] == pytest.approx(c["bid"] * 100, abs=0.01)
        assert c["collateral_per_contract"] == pytest.approx(spot * 100, abs=0.01)
        assert c["max_profit_per_contract"] == pytest.approx((c["strike"] - spot + c["bid"]) * 100, abs=0.02)
        assert c["delta_target_distance"] == pytest.approx(abs(c["delta"] - 0.30), abs=1e-4)

    # Expected candidate universe recomputed from the raw fixture.
    raw_rows = _aapl_raw_rows()
    expected = 0
    for r in raw_rows:
        raw = r["raw"]
        dte = (r["expiry_date"] - date(2026, 12, 31)).days
        if (
            r["type"] == "call"
            and 14 <= dte <= 45
            and (raw["open_interest"] or 0) >= 100
            and (raw["volume"] or 0) >= 10
            and (raw["bid"] or 0) > 0
            and raw["delta"] is not None
            and abs(raw["delta"] - 0.30) <= 0.15
        ):
            expected += 1
    assert result["candidate_count"] == expected

    # One candidate checked end-to-end against its raw Cboe row.
    known = next(c for c in candidates if c["contract_symbol"] == "AAPL270115C00350000")
    raw = next(r["raw"] for r in raw_rows if r["symbol"] == "AAPL270115C00350000")
    assert known["strike"] == 350.0 and known["dte"] == 15
    assert known["bid"] == raw["bid"] == 1.65
    assert known["delta"] == pytest.approx(raw["delta"])
    assert known["static_return"] == pytest.approx((1.65 + 350.0 - 336.63) / 336.63, abs=1e-5)
    assert known["annualized_static_return"] == pytest.approx(
        ((1.65 + 350.0 - 336.63) / 336.63) * 365 / 15, abs=1e-5
    )


def test_screener_cash_secured_puts(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    spot = 336.63
    result = service.screener("AAPL", strategy="cash_secured_put", min_dte=7, max_dte=60)
    assert result["strategy"] == "cash_secured_put"
    assert result["filters"]["signed_target_delta"] == -0.30
    assert result["candidate_count"] > 0
    for c in result["candidates"]:
        assert c["type"] == "put"
        assert -0.45 <= c["delta"] <= -0.15
        assert c["static_return"] == pytest.approx(c["bid"] / c["strike"], abs=1e-5)
        assert c["return_if_unchanged"] == pytest.approx(c["static_return"], abs=1e-6)
        assert c["annualized_static_return"] == pytest.approx(c["static_return"] * 365 / c["dte"], abs=1e-4)
        assert c["downside_protection"] == pytest.approx((spot - (c["strike"] - c["bid"])) / spot, abs=1e-5)
        assert c["breakeven"] == pytest.approx(c["strike"] - c["bid"], abs=1e-6)
        assert c["otm_percent"] == pytest.approx((spot - c["strike"]) / spot * 100, abs=0.01)
        assert c["collateral_per_contract"] == pytest.approx(c["strike"] * 100, abs=0.01)
        assert c["max_profit_per_contract"] == pytest.approx(c["bid"] * 100, abs=0.02)
        assert 7 <= c["dte"] <= 60


def test_screener_expiry_override_no_candidates_and_zero_dte(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    exact = service.screener("AAPL", expiry="2027-05-21", min_dte=14, max_dte=45)
    assert exact["candidate_count"] > 0
    assert all(c["expiry"] == "2027-05-21" and c["dte"] == 141 for c in exact["candidates"])
    empty = service.screener("AAPL", min_open_interest=10_000_000)
    assert empty["candidate_count"] == 0 and empty["candidates"] == []
    assert any("No contracts matched" in note for note in empty["notes"])
    zero = service.screener(
        "AAPL", expiry="2026-12-31", target_delta=0.5, delta_tolerance=0.5,
        min_open_interest=0, min_volume=0, limit=100,
    )
    assert zero["candidate_count"] > 0
    assert all(c["dte"] == 0 for c in zero["candidates"])
    assert all(c["annualized_static_return"] is None for c in zero["candidates"])


def test_screener_rejects_index_crypto_and_bad_arguments(build_service):
    spx_service, _, _ = build_service([cboe_route("_SPX", "cboe_spx_20261231.json")])
    with pytest.raises(service_mod_error()) as excinfo:
        spx_service.screener("SPX")
    assert excinfo.value.reason == "unsupported"
    assert "cash-settled" in str(excinfo.value)

    btc_service, _, _ = build_service(deribit_routes("BTC"))
    with pytest.raises(service_mod_error()) as excinfo:
        btc_service.screener("BTC")
    assert excinfo.value.reason == "unsupported"
    assert "coin-settled" in str(excinfo.value)

    service, _, _ = build_service([cboe_route("AAPL")])
    with pytest.raises(ValueError):
        service.screener("AAPL", strategy="iron_condor")
    with pytest.raises(ValueError):
        service.screener("AAPL", target_delta=1.5)
    with pytest.raises(ValueError):
        service.screener("AAPL", delta_tolerance=-0.1)
    with pytest.raises(ValueError):
        service.screener("AAPL", min_dte=60, max_dte=10)
    with pytest.raises(ValueError):
        service.screener("AAPL", expiry="bad")
    with pytest.raises(ValueError):
        service.screener("AAPL", limit=0)


# ── options_unusual ─────────────────────────────────────────────────────────


def test_unusual_ranking_and_filters(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    result = service.unusual("AAPL", min_volume=1000, min_volume_oi_ratio=1.0, limit=10)
    assert result["returned"] == min(result["candidate_count"], 10)
    assert result["source"] == "cboe"
    rows = result["rows"]
    assert [r["unusual_rank"] for r in rows] == list(range(1, len(rows) + 1))
    ratios = [r["volume_oi_ratio"] for r in rows]
    assert ratios == sorted(ratios, reverse=True)
    for r in rows:
        assert r["volume"] >= 1000
        expected_ratio = r["volume"] / max(r["open_interest"] or 0, 1)
        assert r["volume_oi_ratio"] == pytest.approx(expected_ratio, abs=0.002)
        assert r["open_interest_zero"] == ((r["open_interest"] or 0) == 0)
        if r["mid"] is not None:
            assert r["estimated_premium_turnover"] == pytest.approx(r["mid"] * r["volume"] * 100, abs=0.02)

    # The top contract is the fixture row with the highest volume/OI among the filters.
    raw_rows = _aapl_raw_rows()
    best = None
    best_ratio = -1.0
    for r in raw_rows:
        raw = r["raw"]
        vol = raw["volume"] or 0
        oi = raw["open_interest"] or 0
        ratio = vol / max(oi, 1)
        if vol >= 1000 and ratio >= 1.0 and (ratio > best_ratio or (ratio == best_ratio and vol > (best["raw"]["volume"] or 0))):
            best, best_ratio = r, ratio
    assert rows[0]["contract_symbol"] == best["symbol"]
    assert rows[0]["volume_oi_ratio"] == pytest.approx(best_ratio, abs=0.002)

    filtered = service.unusual("AAPL", expiry="2027-01-15", option_type="put", min_volume=100, min_volume_oi_ratio=0.0, limit=50)
    assert filtered["candidate_count"] > 0
    assert all(r["expiry"] == "2027-01-15" and r["type"] == "put" for r in filtered["rows"])
    empty = service.unusual("AAPL", min_volume=10_000_000, min_volume_oi_ratio=5.0)
    assert empty["candidate_count"] == 0 and empty["rows"] == []
    assert any("not a directional signal" in note for note in empty["notes"])


def test_unusual_zero_open_interest_and_crypto(build_service):
    service, _, _ = build_service([edge_route()])
    result = service.unusual("TEST", min_volume=100, min_volume_oi_ratio=0.0, limit=10)
    # Synthetic edge fixture: call 500/0 -> 500, call 1200/500 = 2.4, put 10/50 = 0.2.
    assert [r["contract_symbol"] for r in result["rows"]] == [
        "TEST270115C00110000", "TEST270115C00100000",
    ]
    assert result["rows"][0]["open_interest_zero"] is True
    assert result["rows"][0]["volume_oi_ratio"] == 500.0
    assert result["rows"][0]["unusual_rank"] == 1
    low = service.unusual("TEST", min_volume=1, min_volume_oi_ratio=0.1, limit=10)
    assert low["candidate_count"] == 3
    assert low["rows"][-1]["contract_symbol"] == "TEST270115P00095000"
    assert low["rows"][-1]["volume_oi_ratio"] == 0.2

    btc_service, _, _ = build_service(deribit_routes("BTC"))
    crypto = btc_service.unusual("BTC", min_volume=50, min_volume_oi_ratio=0.05, limit=10)
    assert crypto["source"] == "deribit" and crypto["premium_currency"] == "BTC"
    assert crypto["candidate_count"] > 0
    assert all(r["estimated_premium_turnover"] is None for r in crypto["rows"])
    assert all(r["premium_currency"] == "BTC" for r in crypto["rows"])


def test_unusual_validation(build_service):
    service, _, _ = build_service([cboe_route("AAPL")])
    with pytest.raises(ValueError):
        service.unusual("AAPL", min_volume=-1)
    with pytest.raises(ValueError):
        service.unusual("AAPL", min_volume_oi_ratio=-0.5)
    with pytest.raises(ValueError):
        service.unusual("AAPL", limit=0)
    with pytest.raises(ValueError):
        service.unusual("AAPL", option_type="straddle")
    with pytest.raises(ValueError):
        service.unusual("AAPL", expiry="12/31/2026")
