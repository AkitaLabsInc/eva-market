"""Offline unit tests for util.py and indicators.py."""

from __future__ import annotations

import pytest
from conftest import CLOCK, submodule


@pytest.fixture(scope="module")
def util_mod():
    return submodule("util")


@pytest.fixture(scope="module")
def ind_mod():
    return submodule("indicators")


# ── numbers / time ─────────────────────────────────────────────────────────────


def test_as_float_tolerates_provider_strings(util_mod):
    assert util_mod.as_float("1,234.5") == 1234.5
    assert util_mod.as_float("0.3796%") == 0.3796
    assert util_mod.as_float("$12.50") == 12.5
    assert util_mod.as_float("nope") is None
    assert util_mod.as_float(float("nan")) is None
    assert util_mod.as_float(True) is None


def test_iso_round_trip(util_mod):
    iso = util_mod.iso_utc(CLOCK)
    assert iso == "2026-12-31T20:46:30Z"
    parsed = util_mod.parse_iso_utc(iso)
    assert parsed is not None and parsed.timestamp() == CLOCK
    assert util_mod.parse_iso_utc("2026-12-31").strftime("%H:%M:%S") == "00:00:00"
    assert util_mod.parse_iso_utc("not a date") is None


def test_fmt_num(util_mod):
    assert util_mod.fmt_num(49161.55) == "49,161.55"
    assert util_mod.fmt_num(0.00001234) == "0.00001234"
    assert util_mod.fmt_num(100.0) == "100"
    assert util_mod.fmt_num(None) == "—"


# ── symbols ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "asset_class", "expected"),
    [
        ("BTC-USD", "auto", ("BTC-USD", "crypto")),
        ("btc", "auto", ("BTC-USD", "crypto")),
        ("BTC/USD", "auto", ("BTC-USD", "crypto")),
        ("ethusdt", "auto", ("ETH-USDT", "crypto")),
        ("EUR/USD", "auto", ("EUR/USD", "fx")),
        ("eurusd", "auto", ("EUR/USD", "fx")),
        ("EURUSD=X", "auto", ("EUR/USD", "fx")),
        ("aapl", "auto", ("AAPL", "equity")),
        ("BRK.B", "auto", ("BRK.B", "equity")),
        ("^GSPC", "auto", ("^GSPC", "equity")),
        ("BTC", "crypto", ("BTC-USD", "crypto")),
        ("EURUSD", "fx", ("EUR/USD", "fx")),
    ],
)
def test_resolve_symbol(util_mod, raw, asset_class, expected):
    assert util_mod.resolve_symbol(raw, asset_class) == expected


def test_resolve_symbol_rejects_bad_input(util_mod):
    with pytest.raises(util_mod.SymbolError):
        util_mod.resolve_symbol("", "auto")
    with pytest.raises(util_mod.SymbolError):
        util_mod.resolve_symbol("EUR/USD", "equity")  # slash is not an equity ticker
    with pytest.raises(util_mod.SymbolError):
        util_mod.resolve_symbol("EURO", "fx")
    with pytest.raises(util_mod.SymbolError):
        util_mod.resolve_symbol("AAPL", "bonds")
    with pytest.raises(util_mod.SymbolError):
        util_mod.resolve_symbol("has space", "auto")


def test_normalize_interval_aliases(util_mod):
    assert util_mod.normalize_interval("1day") == "1d"
    assert util_mod.normalize_interval("daily") == "1d"
    assert util_mod.normalize_interval("1M") == "1mo"
    assert util_mod.normalize_interval("weekly") == "1w"
    assert util_mod.normalize_interval("4h") == "4h"
    with pytest.raises(ValueError):
        util_mod.normalize_interval("3h")


def test_is_stale_windows(util_mod):
    assert util_mod.is_stale("2026-12-31T20:40:00Z", "realtime", CLOCK) is False
    assert util_mod.is_stale("2026-12-31T20:20:00Z", "realtime", CLOCK) is True
    assert util_mod.is_stale("2026-12-31T00:00:00Z", "eod", CLOCK) is False
    assert util_mod.is_stale("2026-12-20T00:00:00Z", "eod", CLOCK) is True
    assert util_mod.is_stale(None, "realtime", CLOCK) is True


# ── quiet hours ────────────────────────────────────────────────────────────────


def test_quiet_hours_disabled_when_empty(util_mod):
    state = util_mod.quiet_hours_state(CLOCK, "", "", "UTC")
    assert state["active"] is False and state["configured"] is False
    assert state["timezone"] == "UTC"


def test_quiet_hours_overnight_window(util_mod):
    at_2330 = util_mod.parse_iso_utc("2026-12-31T23:30:00Z").timestamp()
    at_0600 = util_mod.parse_iso_utc("2027-01-01T06:00:00Z").timestamp()
    at_1200 = util_mod.parse_iso_utc("2026-12-31T12:00:00Z").timestamp()
    assert util_mod.quiet_hours_state(at_2330, "22:00", "07:00", "UTC")["active"] is True
    assert util_mod.quiet_hours_state(at_0600, "22:00", "07:00", "UTC")["active"] is True
    state = util_mod.quiet_hours_state(at_1200, "22:00", "07:00", "UTC")
    assert state["active"] is False and state["configured"] is True
    # end boundary is exclusive, start boundary inclusive
    at_0700 = util_mod.parse_iso_utc("2027-01-01T07:00:00Z").timestamp()
    at_2200 = util_mod.parse_iso_utc("2026-12-31T22:00:00Z").timestamp()
    assert util_mod.quiet_hours_state(at_0700, "22:00", "07:00", "UTC")["active"] is False
    assert util_mod.quiet_hours_state(at_2200, "22:00", "07:00", "UTC")["active"] is True


def test_quiet_hours_daytime_window(util_mod):
    at_1300 = util_mod.parse_iso_utc("2026-12-31T13:00:00Z").timestamp()
    state = util_mod.quiet_hours_state(at_1300, "12:00", "14:00", "UTC")
    assert state["active"] is True


def test_quiet_hours_invalid_values_are_disabled_with_note(util_mod):
    state = util_mod.quiet_hours_state(CLOCK, "25:00", "07:00", "UTC")
    assert state["active"] is False and state["configured"] is False
    assert "HH:MM" in state["note"]
    state = util_mod.quiet_hours_state(CLOCK, "22:00", "22:00", "UTC")
    assert state["configured"] is False and "equals" in state["note"]


def test_quiet_hours_unknown_timezone_falls_back_to_utc(util_mod):
    at_2330 = util_mod.parse_iso_utc("2026-12-31T23:30:00Z").timestamp()
    state = util_mod.quiet_hours_state(at_2330, "22:00", "07:00", "Mars/Olympus")
    assert state["active"] is True and state["timezone"] == "UTC"
    assert "unknown timezone" in state["note"]


def test_quiet_hours_local_timezone_matches_system_offset(util_mod):
    from datetime import datetime

    now = datetime(2026, 12, 31, 12, 0, tzinfo=util_mod.UTC).timestamp()
    state = util_mod.quiet_hours_state(now, "22:00", "07:00", "local")
    local_hour = datetime.fromtimestamp(now).astimezone().hour
    expected = local_hour >= 22 or local_hour < 7
    assert state["active"] is expected


# ── indicators ────────────────────────────────────────────────────────────────


def test_sma_series_and_last(ind_mod):
    assert ind_mod.sma_series([1, 2, 3, 4, 5], 3) == [None, None, 2.0, 3.0, 4.0]
    assert ind_mod.sma_last([1, 2, 3, 4, 5], 3) == 4.0
    assert ind_mod.sma_last([1, 2], 3) is None
    with pytest.raises(ValueError):
        ind_mod.sma_series([1, 2], 0)


def test_rsi_matches_wilder_reference(ind_mod):
    closes = [
        44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42,
        45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28,
    ]
    value = ind_mod.rsi(closes, 14)
    assert value is not None and abs(value - 70.464) < 0.01


def test_rsi_edge_cases(ind_mod):
    assert ind_mod.rsi([5.0] * 20, 14) == 50.0
    assert ind_mod.rsi([float(x) for x in range(1, 30)], 14) == 100.0
    assert ind_mod.rsi([float(x) for x in range(30, 0, -1)], 14) == 0.0
    assert ind_mod.rsi([1.0] * 14, 14) is None  # needs period + 1 closes
    with pytest.raises(ValueError):
        ind_mod.rsi([1.0, 2.0], 1)


def test_rsi_low_synthetic_fixture(ind_mod, util_mod):
    from conftest import fixture_json

    bars = fixture_json("synthetic_coinbase_candles_rsi_low.json")
    closes, _ = ind_mod.closes_of(
        [{"c": row[4]} for row in bars]
    )
    value = ind_mod.rsi(closes, 14)
    assert value is not None and value < 20


def test_sma_cross_detects_golden_and_death(ind_mod):
    golden = [100.0] * 12
    for _ in range(5):
        golden.append(golden[-1] * 0.995)
    golden.append(golden[-1] * 1.08)
    result = ind_mod.sma_cross(golden, 3, 8)
    assert result is not None and result["direction"] == "golden" and result["fast"] > result["slow"]

    death = [100.0] * 12
    for _ in range(5):
        death.append(death[-1] * 1.005)
    death.append(death[-1] * 0.92)
    result = ind_mod.sma_cross(death, 3, 8)
    assert result is not None and result["direction"] == "death" and result["fast"] < result["slow"]


def test_sma_cross_needs_enough_closes_and_no_cross_when_trending(ind_mod):
    assert ind_mod.sma_cross([1, 2, 3, 4], 2, 5) is None
    result = ind_mod.sma_cross([float(x) for x in range(1, 20)], 2, 5)
    assert result is not None and result["direction"] is None and result["above"] is True
    with pytest.raises(ValueError):
        ind_mod.sma_cross([1.0] * 20, 5, 5)


def test_volume_spike_ratio_uses_prior_window(ind_mod):
    bars = [{"t": f"2026-12-{i + 1:02d}T00:00:00Z", "v": 1000 + i} for i in range(20)]
    bars.append({"t": "2026-12-31T00:00:00Z", "v": 9000})
    result = ind_mod.volume_spike_ratio(bars, 20)
    assert result is not None
    avg = sum(1000 + i for i in range(20)) / 20
    assert result["ratio"] == pytest.approx(9000 / avg)
    assert result["bars_used"] == 20


def test_volume_spike_ratio_returns_none_when_insufficient_or_missing(ind_mod):
    assert ind_mod.volume_spike_ratio([{"v": 1}] * 5, 5) is None
    bars = [{"v": None}] * 4 + [{"v": 100}]
    assert ind_mod.volume_spike_ratio(bars, 4) is None
    zero = [{"v": 0}] * 4 + [{"v": 100}]
    assert ind_mod.volume_spike_ratio(zero, 4) is None


def test_range_52w_uses_prior_bars_and_reports_coverage(ind_mod, util_mod):
    from conftest import fixture_json

    bars = [
        {
            "t": util_mod.iso_utc(row[0]),
            "h": row[2],
            "l": row[1],
            "c": row[4],
        }
        for row in fixture_json("synthetic_coinbase_candles_52w_high.json")
    ]
    result = ind_mod.range_52w(bars, CLOCK, 365)
    assert result is not None
    assert result["high"] == 47470.0
    assert result["low"] == 32505.0
    assert 360 <= result["window_days"] <= 365
    assert result["bars_used"] >= 360


def test_range_52w_short_history_is_reported(ind_mod, util_mod):
    bars = [
        {"t": util_mod.iso_utc(CLOCK - (30 - i) * 86400), "h": 10 + i, "l": 9 + i, "c": 9.5 + i}
        for i in range(30)
    ]
    result = ind_mod.range_52w(bars, CLOCK, 365)
    assert result is not None and result["window_days"] < 40
    assert ind_mod.range_52w(bars[:2], CLOCK, 365) is None
