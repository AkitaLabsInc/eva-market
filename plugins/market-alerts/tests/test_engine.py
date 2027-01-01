"""Offline unit tests for engine.py: rule validation, evaluation and transitions."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from conftest import CLOCK, fixture_json, submodule

NOW_ISO = "2026-12-31T20:46:30Z"
QUIET_OFF = {"active": False, "configured": True, "start": "22:00", "end": "07:00"}
QUIET_ON = {"active": True, "configured": True, "start": "22:00", "end": "07:00"}
CFG = {"default_cooldown_minutes": 60}


@pytest.fixture(scope="module")
def engine():
    return submodule("engine")


def make_rule(rule_type="price_above", params=None, **extra):
    rule = {
        "id": 1,
        "watch_id": 2,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "watch_label": "",
        "rule_type": rule_type,
        "label": "",
        "params": params or {},
        "cooldown_minutes": None,
        "respect_quiet_hours": True,
        "enabled": True,
        "state": 0,
        "pending_alert": 0,
        "pending_since": None,
        "last_event_key": None,
        "last_value": None,
        "last_alert_type": None,
        "last_alert_at": None,
        "last_triggered_at": None,
        "last_checked_at": None,
        "last_note": None,
    }
    rule.update(extra)
    return rule


def make_quote(**overrides):
    quote = {
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "price": 49169.18,
        "currency": "USD",
        "change": None,
        "pct_change": None,
        "previous_close": None,
        "day_high": None,
        "day_low": None,
        "volume": None,
        "bid": "49169.18",
        "ask": "49169.19",
        "week52_high": None,
        "week52_low": None,
        "provider": "coinbase",
        "as_of": "2026-12-31T20:45:54Z",
        "delay": "realtime",
        "stale": False,
        "source": "live",
    }
    quote.update(overrides)
    return quote


def bars_from_candles(fixture_name: str, util_mod):
    rows = fixture_json(fixture_name)
    return [
        {
            "t": util_mod.iso_utc(row[0]),
            "o": row[3],
            "h": row[2],
            "l": row[1],
            "c": row[4],
            "v": row[5],
        }
        for row in rows
    ]


# ── parameter validation ───────────────────────────────────────────────────────


def test_rule_types_and_defaults(engine):
    assert "price_above" in engine.RULE_TYPES
    assert "spread_above" in engine.RULE_TYPES
    assert engine.normalize_rule_params("price_above", {"threshold": 49000}) == {"threshold": 49000.0}
    assert engine.normalize_rule_params("rsi_below", {"threshold": 30}) == {
        "threshold": 30.0,
        "period": 14,
        "interval": "1d",
    }
    assert engine.normalize_rule_params("sma_cross", {}) == {
        "fast": 50,
        "slow": 200,
        "direction": "golden",
        "interval": "1d",
    }
    assert engine.normalize_rule_params("volume_spike", {}) == {"multiplier": 2.0, "avg_period": 20}
    assert engine.normalize_rule_params("high_52w", {}) == {"lookback_days": 365}
    assert engine.normalize_rule_params("spread_above", {"threshold": 0.5}) == {"threshold": 0.5}


def test_interval_aliases_normalise(engine):
    params = engine.normalize_rule_params("rsi_above", {"threshold": 70, "interval": "daily"})
    assert params["interval"] == "1d"
    params = engine.normalize_rule_params("sma_cross", {"fast": 5, "slow": 20, "interval": "weekly"})
    assert params["interval"] == "1w"


def test_volume_spike_and_52w_accept_daily_interval_only(engine):
    params = engine.normalize_rule_params("volume_spike", {"interval": "1d", "multiplier": 3})
    assert "interval" not in params
    assert engine.normalize_rule_params("high_52w", {"interval": "daily"}) == {"lookback_days": 365}
    with pytest.raises(ValueError, match="daily bars only"):
        engine.normalize_rule_params("volume_spike", {"interval": "1h"})
    with pytest.raises(ValueError, match="daily bars only"):
        engine.normalize_rule_params("low_52w", {"interval": "1w"})


@pytest.mark.parametrize(
    ("rule_type", "raw", "needle"),
    [
        ("price_above", {}, "needs a threshold"),
        ("price_above", {"threshold": 0}, "threshold"),
        ("price_above", {"threshold": -5}, "threshold"),
        ("price_below", {"threshold": "abc"}, "threshold"),
        ("pct_change_above", {}, "needs a threshold"),
        ("pct_change_above", {"threshold": -150}, "threshold"),
        ("rsi_below", {"threshold": 30, "period": 1}, "period"),
        ("rsi_below", {"threshold": 30, "period": 101}, "period"),
        ("rsi_below", {"threshold": 120}, "threshold"),
        ("rsi_below", {"threshold": 30, "interval": "3h"}, "interval"),
        ("sma_cross", {"fast": 200, "slow": 50}, "fast must be smaller"),
        ("sma_cross", {"fast": 5, "slow": 5}, "fast must be smaller"),
        ("sma_cross", {"direction": "sideways"}, "direction"),
        ("sma_cross", {"slow": 501}, "slow"),
        ("volume_spike", {"multiplier": 0}, "multiplier"),
        ("volume_spike", {"avg_period": 1}, "avg_period"),
        ("high_52w", {"lookback_days": 10}, "lookback_days"),
        ("low_52w", {"lookback_days": 1000}, "lookback_days"),
        ("spread_above", {}, "needs a threshold"),
        ("spread_above", {"threshold": 200}, "threshold"),
        ("price_above", {"period": 14}, "does not apply"),
        ("sma_cross", {"threshold": 5}, "does not apply"),
        ("nope", {}, "rule type"),
    ],
)
def test_invalid_rule_params(engine, rule_type, raw, needle):
    with pytest.raises(ValueError, match=needle):
        engine.normalize_rule_params(rule_type, raw)


def test_update_merges_existing_params(engine):
    existing = {"threshold": 70.0, "period": 14, "interval": "1d"}
    updated = engine.normalize_rule_params("rsi_above", {"period": 21}, existing=existing)
    assert updated == {"threshold": 70.0, "period": 21, "interval": "1d"}


def test_asset_compatibility(engine):
    engine.check_rule_for_asset("price_above", {"threshold": 1.0}, "fx")
    with pytest.raises(ValueError, match="FX watches support price_above and price_below only"):
        engine.check_rule_for_asset("rsi_above", {"threshold": 70, "period": 14, "interval": "1d"}, "fx")
    with pytest.raises(ValueError, match="crypto history supports intervals"):
        engine.check_rule_for_asset("sma_cross", {"fast": 2, "slow": 3, "direction": "golden", "interval": "1mo"}, "crypto")
    engine.check_rule_for_asset("rsi_above", {"threshold": 70, "period": 14, "interval": "6h"}, "crypto")
    with pytest.raises(ValueError, match="spread_above is available for crypto watches only"):
        engine.check_rule_for_asset("spread_above", {"threshold": 0.5}, "equity")
    with pytest.raises(ValueError, match="equity history supports intervals"):
        engine.check_rule_for_asset("rsi_above", {"threshold": 70, "period": 14, "interval": "6h"}, "equity")
    engine.check_rule_for_asset("rsi_above", {"threshold": 70, "period": 14, "interval": "4h"}, "equity")


def test_condition_texts(engine):
    assert engine.condition_text("price_above", {"threshold": 49000}) == "price >= 49,000"
    assert engine.condition_text("pct_change_below", {"threshold": -5}) == "day change <= -5%"
    assert engine.condition_text("rsi_below", {"threshold": 30, "period": 14, "interval": "1h"}) == "RSI(14, 1h) <= 30"
    assert "golden cross" in engine.condition_text("sma_cross", {"fast": 50, "slow": 200, "direction": "golden", "interval": "1d"})
    assert "2x 20-day average" in engine.condition_text("volume_spike", {"multiplier": 2.0, "avg_period": 20})
    assert engine.condition_text("low_52w", {"lookback_days": 365}) == "price <= 52-week low (365d window)"
    assert engine.condition_text("spread_above", {"threshold": 0.5}) == "bid-ask spread >= 0.5%"


# ── evaluation ────────────────────────────────────────────────────────────────


def test_evaluate_price_rules(engine):
    rule = make_rule("price_above", {"threshold": 49000})
    result = engine.evaluate_rule(rule, make_quote(), {}, now_ts=CLOCK)
    assert result.triggered is True and result.value == 49169.18
    assert "coinbase, realtime, as of 2026-12-31T20:45:54Z" in result.note
    assert result.condition == "price >= 49,000"

    result = engine.evaluate_rule(make_rule("price_below", {"threshold": 49000}), make_quote(), {}, now_ts=CLOCK)
    assert result.triggered is False


def test_evaluate_price_rule_without_quote_or_price(engine):
    rule = make_rule("price_above", {"threshold": 49000})
    assert engine.evaluate_rule(rule, None, {}, now_ts=CLOCK).triggered is None
    assert engine.evaluate_rule(rule, make_quote(price=None), {}, now_ts=CLOCK).triggered is None


def test_evaluate_pct_change_rules(engine):
    rule = make_rule("pct_change_above", {"threshold": 5})
    quote = make_quote(pct_change=6.2, pct_change_source="derived from coinbase daily closes")
    result = engine.evaluate_rule(rule, quote, {}, now_ts=CLOCK)
    assert result.triggered is True and result.value == 6.2
    assert "derived from coinbase daily closes" in result.note
    result = engine.evaluate_rule(make_rule("pct_change_below", {"threshold": -5}), make_quote(pct_change=-6.5), {}, now_ts=CLOCK)
    assert result.triggered is True
    missing = engine.evaluate_rule(rule, make_quote(pct_change=None), {}, now_ts=CLOCK)
    assert missing.triggered is None and "no day change" in missing.note


def test_evaluate_rsi_rules_with_fixture(engine):
    util_mod = submodule("util")
    bars = bars_from_candles("synthetic_coinbase_candles_rsi_low.json", util_mod)
    history = {"1d": {"bars": bars, "provider": "coinbase", "delay": "realtime"}}
    rule = make_rule("rsi_below", {"threshold": 30, "period": 14, "interval": "1d"})
    result = engine.evaluate_rule(rule, make_quote(), history, now_ts=CLOCK)
    assert result.triggered is True
    assert result.value is not None and 0 < result.value < 20
    assert "RSI(14, 1d)" in result.note and "coinbase, realtime" in result.note
    result = engine.evaluate_rule(make_rule("rsi_above", {"threshold": 30, "period": 14, "interval": "1d"}), make_quote(), history, now_ts=CLOCK)
    assert result.triggered is False


def test_evaluate_rsi_insufficient_history_or_error(engine):
    rule = make_rule("rsi_below", {"threshold": 30, "period": 14, "interval": "1d"})
    result = engine.evaluate_rule(rule, make_quote(), {"1d": {"bars": [{"t": "2026-12-31T00:00:00Z", "c": 1.0}], "provider": "coinbase"}}, now_ts=CLOCK)
    assert result.triggered is None and "needs at least 15 closes" in result.note
    result = engine.evaluate_rule(rule, make_quote(), {"1d": {"error": "boom"}}, now_ts=CLOCK)
    assert result.triggered is None and "1d history unavailable: boom" in result.note
    result = engine.evaluate_rule(rule, make_quote(), {}, now_ts=CLOCK)
    assert result.triggered is None and "no 1d history was fetched" in result.note


def test_evaluate_sma_cross_golden(engine):
    util_mod = submodule("util")
    bars = bars_from_candles("synthetic_coinbase_candles_golden_cross.json", util_mod)
    history = {"1d": {"bars": bars, "provider": "kraken", "delay": "realtime"}}
    rule = make_rule("sma_cross", {"fast": 3, "slow": 8, "direction": "golden", "interval": "1d"})
    result = engine.evaluate_rule(rule, make_quote(price=bars[-1]["c"]), history, now_ts=CLOCK)
    assert result.triggered is True
    assert result.event_key == bars[-1]["t"]
    assert "crossed above" in result.note and "kraken" in result.note
    other = engine.evaluate_rule(make_rule("sma_cross", {"fast": 3, "slow": 8, "direction": "death", "interval": "1d"}), make_quote(price=bars[-1]["c"]), history, now_ts=CLOCK)
    assert other.triggered is False and other.event_key is None
    assert "no death cross" in other.note


def test_evaluate_sma_cross_insufficient(engine):
    rule = make_rule("sma_cross", {"fast": 3, "slow": 8, "direction": "golden", "interval": "1d"})
    bars = [{"t": f"2026-12-{i + 1:02d}T00:00:00Z", "c": 10.0 + i} for i in range(5)]
    result = engine.evaluate_rule(rule, make_quote(), {"1d": {"bars": bars, "provider": "coinbase"}}, now_ts=CLOCK)
    assert result.triggered is None and "needs at least 9 closes" in result.note


def test_evaluate_volume_spike(engine):
    util_mod = submodule("util")
    bars = bars_from_candles("synthetic_coinbase_candles_volume_spike.json", util_mod)
    history = {"1d": {"bars": bars, "provider": "coinbase", "delay": "realtime"}}
    result = engine.evaluate_rule(make_rule("volume_spike", {"multiplier": 3.0, "avg_period": 20}), make_quote(price=100), history, now_ts=CLOCK)
    assert result.triggered is True and result.value == 5.0
    assert "5.00x" in result.note
    result = engine.evaluate_rule(make_rule("volume_spike", {"multiplier": 6.0, "avg_period": 20}), make_quote(price=100), history, now_ts=CLOCK)
    assert result.triggered is False


def test_evaluate_volume_spike_insufficient(engine):
    rule = make_rule("volume_spike", {"multiplier": 2.0, "avg_period": 20})
    result = engine.evaluate_rule(rule, make_quote(), {"1d": {"bars": [{"t": "2026-12-31T00:00:00Z", "v": 1}], "provider": "coinbase"}}, now_ts=CLOCK)
    assert result.triggered is None and "needs 21 daily bars" in result.note


def test_evaluate_52w_uses_quote_range_first(engine):
    quote = make_quote(price=49000, week52_high=48000, week52_low=30000)
    high = engine.evaluate_rule(make_rule("high_52w", {"lookback_days": 365}), quote, {}, now_ts=CLOCK)
    assert high.triggered is True and "provider's 52-week range" in high.note
    low = engine.evaluate_rule(make_rule("low_52w", {"lookback_days": 365}), make_quote(price=29000, week52_low=30000), {}, now_ts=CLOCK)
    assert low.triggered is True
    not_high = engine.evaluate_rule(make_rule("high_52w", {"lookback_days": 365}), make_quote(price=47000, week52_high=48000), {}, now_ts=CLOCK)
    assert not_high.triggered is False


def test_evaluate_52w_from_history_fixture(engine):
    util_mod = submodule("util")
    bars = bars_from_candles("synthetic_coinbase_candles_52w_high.json", util_mod)
    history = {"1d": {"bars": bars, "provider": "kraken", "delay": "realtime"}}
    result = engine.evaluate_rule(make_rule("high_52w", {"lookback_days": 365}), make_quote(price=49169.18), history, now_ts=CLOCK)
    assert result.triggered is True
    assert "52-week high 47,470" in result.note and "covering 3" in result.note
    result = engine.evaluate_rule(make_rule("low_52w", {"lookback_days": 365}), make_quote(price=49169.18), history, now_ts=CLOCK)
    assert result.triggered is False


def test_evaluate_52w_short_history_is_skipped(engine):
    util_mod = submodule("util")
    bars = [
        {"t": util_mod.iso_utc(CLOCK - (120 - i) * 86400), "h": 100.0 + i, "l": 90.0 + i, "c": 95.0 + i}
        for i in range(120)
    ]
    result = engine.evaluate_rule(make_rule("high_52w", {"lookback_days": 365}), make_quote(price=500), {"1d": {"bars": bars, "provider": "coinbase"}}, now_ts=CLOCK)
    assert result.triggered is None and "only" in result.note and "days available" in result.note


def test_evaluate_spread(engine):
    rule = make_rule("spread_above", {"threshold": 0.5})
    quote = make_quote(bid=100.0, ask=101.0)
    result = engine.evaluate_rule(rule, quote, {}, now_ts=CLOCK)
    assert result.triggered is True
    assert result.value == pytest.approx((1.0 / 100.5) * 100, abs=1e-3)
    assert engine.evaluate_rule(make_rule("spread_above", {"threshold": 2.0}), quote, {}, now_ts=CLOCK).triggered is False
    missing = engine.evaluate_rule(rule, make_quote(bid=None, ask=None), {}, now_ts=CLOCK)
    assert missing.triggered is None and "no bid/ask" in missing.note
    invalid = engine.evaluate_rule(rule, make_quote(bid=101, ask=100), {}, now_ts=CLOCK)
    assert invalid.triggered is None and "invalid" in invalid.note


# ── transitions ────────────────────────────────────────────────────────────────


def ev(triggered=True, value=49169.18, note="price 49169.18 (coinbase, realtime)", event_key=None):
    return submodule("engine").Evaluation(
        triggered, value, "price >= 49,000", note, event_key=event_key
    )


def test_transition_triggers_once_then_cooldown(engine):
    rule = make_rule("price_above", {"threshold": 49000})
    out = engine.transition(rule, ev(), cfg=CFG, now_ts=CLOCK, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "triggered" and out["suppressed"] is None
    assert out["updates"]["state"] == 1 and out["updates"]["last_alert_at"] == CLOCK
    assert out["alert"]["message"].startswith("BTC-USD — price 49169.18")
    assert out["alert"]["at"] == NOW_ISO

    rule2 = make_rule("price_above", {"threshold": 49000}, state=1, last_alert_at=CLOCK, last_alert_type="triggered")
    out = engine.transition(rule2, ev(), cfg=CFG, now_ts=CLOCK + 60, quiet=QUIET_OFF)
    assert out["alert"] is None and out["suppressed"] == "cooldown"
    assert "next reminder after" in out["suppressed_detail"]
    assert out["updates"]["last_alert_at"] == CLOCK

    out = engine.transition(rule2, ev(), cfg=CFG, now_ts=CLOCK + 3600, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "still_triggered"
    assert out["updates"]["last_alert_type"] == "still_triggered"
    assert out["updates"]["last_alert_at"] == CLOCK + 3600


def test_transition_cooldown_zero_never_repeats(engine):
    rule = make_rule("price_above", {"threshold": 49000}, state=1, last_alert_at=CLOCK, cooldown_minutes=0)
    out = engine.transition(rule, ev(), cfg=CFG, now_ts=CLOCK + 999999, quiet=QUIET_OFF)
    assert out["alert"] is None and out["suppressed"] == "cooldown"
    assert "repeats are disabled" in out["suppressed_detail"]


def test_transition_resolved_is_alerted_once(engine):
    rule = make_rule("price_above", {"threshold": 49000}, state=1, last_alert_at=CLOCK)
    out = engine.transition(rule, ev(triggered=False), cfg=CFG, now_ts=CLOCK + 60, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "resolved"
    assert "condition no longer met" in out["alert"]["message"]
    assert out["updates"]["state"] == 0 and out["updates"]["last_alert_at"] == CLOCK + 60
    calm = make_rule("price_above", {"threshold": 49000}, state=0)
    out = engine.transition(calm, ev(triggered=False), cfg=CFG, now_ts=CLOCK + 60, quiet=QUIET_OFF)
    assert out["alert"] is None and out["suppressed"] is None and out["updates"]["state"] == 0


def test_transition_unknown_leaves_state_untouched(engine):
    rule = make_rule("rsi_below", {"threshold": 30, "period": 14, "interval": "1d"}, state=1, last_alert_at=CLOCK)
    out = engine.transition(rule, ev(triggered=None, value=None, note="not enough bars"), cfg=CFG, now_ts=CLOCK + 60, quiet=QUIET_OFF)
    assert out["alert"] is None and out["updates"]["state"] == 1
    assert out["updates"]["last_alert_at"] == CLOCK
    assert out["updates"]["last_note"] == "not enough bars"


def test_transition_quiet_hours_holds_then_delivers_deferred(engine):
    rule = make_rule("price_above", {"threshold": 49000})
    out = engine.transition(rule, ev(), cfg=CFG, now_ts=CLOCK, quiet=QUIET_ON)
    assert out["alert"] is None and out["suppressed"] == "quiet_hours"
    assert out["updates"]["state"] == 1 and out["updates"]["pending_alert"] == 1
    assert out["updates"]["pending_since"] == CLOCK
    assert out["updates"]["last_alert_at"] is None

    held = make_rule(
        "price_above", {"threshold": 49000}, state=1, pending_alert=1, pending_since=CLOCK
    )
    out = engine.transition(held, ev(), cfg=CFG, now_ts=CLOCK + 600, quiet=QUIET_ON)
    assert out["alert"] is None and out["suppressed"] == "quiet_hours"

    out = engine.transition(held, ev(), cfg=CFG, now_ts=CLOCK + 36000, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "triggered" and out["alert"]["deferred"] is True
    assert "held during quiet hours" in out["alert"]["message"]
    assert out["updates"]["pending_alert"] == 0
    assert out["updates"]["last_alert_at"] == CLOCK + 36000


def test_transition_pending_resolved_is_dropped(engine):
    rule = make_rule("price_above", {"threshold": 49000}, state=1, pending_alert=1, pending_since=CLOCK)
    out = engine.transition(rule, ev(triggered=False), cfg=CFG, now_ts=CLOCK + 600, quiet=QUIET_OFF)
    assert out["alert"] is None and out["suppressed"] == "pending_resolved"
    assert out["updates"]["state"] == 0 and out["updates"]["pending_alert"] == 0


def test_transition_rule_can_ignore_quiet_hours(engine):
    rule = make_rule("price_above", {"threshold": 49000}, respect_quiet_hours=False)
    out = engine.transition(rule, ev(), cfg=CFG, now_ts=CLOCK, quiet=QUIET_ON)
    assert out["alert"]["type"] == "triggered" and out["suppressed"] is None


def test_transition_resolution_suppressed_during_quiet_hours(engine):
    rule = make_rule("price_above", {"threshold": 49000}, state=1, last_alert_at=CLOCK)
    out = engine.transition(rule, ev(triggered=False), cfg=CFG, now_ts=CLOCK + 60, quiet=QUIET_ON)
    assert out["alert"] is None and out["suppressed"] == "quiet_hours"
    assert out["updates"]["state"] == 0
    assert out["updates"]["last_alert_type"] is None


def test_transition_still_triggered_quiet_defers_repeat_without_losing_timer(engine):
    rule = make_rule("price_above", {"threshold": 49000}, state=1, last_alert_at=CLOCK)
    out = engine.transition(rule, ev(), cfg=CFG, now_ts=CLOCK + 3600, quiet=QUIET_ON)
    assert out["alert"] is None and out["suppressed"] == "quiet_hours"
    assert out["updates"]["last_alert_at"] == CLOCK
    out = engine.transition(rule, ev(), cfg=CFG, now_ts=CLOCK + 3660, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "still_triggered"


def test_transition_event_rule_dedupes_by_bar(engine):
    rule = make_rule("sma_cross", {"fast": 3, "slow": 8, "direction": "golden", "interval": "1d"})
    cross = ev(event_key="2026-12-31T00:00:00Z", note="SMA(3) crossed above SMA(8)")
    out = engine.transition(rule, cross, cfg=CFG, now_ts=CLOCK, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "triggered"
    assert out["updates"]["last_event_key"] == "2026-12-31T00:00:00Z"
    assert out["updates"]["state"] == 1

    rule2 = make_rule(
        "sma_cross", {"fast": 3, "slow": 8, "direction": "golden", "interval": "1d"},
        state=1, last_event_key="2026-12-31T00:00:00Z", last_alert_at=CLOCK,
    )
    out = engine.transition(rule2, cross, cfg=CFG, now_ts=CLOCK + 3600, quiet=QUIET_OFF)
    assert out["alert"] is None and out["suppressed"] == "dedupe_event"
    assert "already alerted" in out["suppressed_detail"]

    newer = ev(event_key="2027-01-01T00:00:00Z", note="SMA(3) crossed above SMA(8)")
    out = engine.transition(rule2, newer, cfg=CFG, now_ts=CLOCK + 86400, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "triggered"
    assert out["updates"]["last_event_key"] == "2027-01-01T00:00:00Z"

    out = engine.transition(rule2, ev(triggered=False, event_key=None, note="no golden cross"), cfg=CFG, now_ts=CLOCK + 86400, quiet=QUIET_OFF)
    assert out["alert"] is None and out["updates"]["state"] == 0
    assert out["updates"]["last_event_key"] is None


def test_transition_event_rule_quiet_hold_delivers_deferred(engine):
    rule = make_rule("sma_cross", {"fast": 3, "slow": 8, "direction": "golden", "interval": "1d"})
    cross = ev(event_key="2026-12-31T00:00:00Z", note="SMA(3) crossed above SMA(8)")
    out = engine.transition(rule, cross, cfg=CFG, now_ts=CLOCK, quiet=QUIET_ON)
    assert out["alert"] is None and out["suppressed"] == "quiet_hours"
    assert out["updates"]["pending_alert"] == 1
    assert out["updates"]["last_event_key"] == "2026-12-31T00:00:00Z"

    held = make_rule(
        "sma_cross", {"fast": 3, "slow": 8, "direction": "golden", "interval": "1d"},
        state=1, pending_alert=1, pending_since=CLOCK, last_event_key="2026-12-31T00:00:00Z",
    )
    out = engine.transition(held, cross, cfg=CFG, now_ts=CLOCK + 3600, quiet=QUIET_OFF)
    assert out["alert"]["type"] == "triggered" and out["alert"]["deferred"] is True
    assert out["updates"]["pending_alert"] == 0
    assert out["updates"]["last_event_key"] == "2026-12-31T00:00:00Z"


def test_effective_cooldown_uses_explicit_or_default(engine):
    assert engine.effective_cooldown({"cooldown_minutes": None}, CFG) == 60
    assert engine.effective_cooldown({"cooldown_minutes": 0}, CFG) == 0
    assert engine.effective_cooldown({"cooldown_minutes": 15}, CFG) == 15


def test_render_alert_text(engine):
    assert engine.render_alert_text([]) == ""
    alerts = [
        {"type": "triggered", "message": "BTC-USD — price 49169.18 — condition met: price >= 49,000", "deferred": False},
        {"type": "resolved", "message": "AAPL — price 300 — condition no longer met: price <= 310", "deferred": False},
        {"type": "still_triggered", "message": "EUR/USD — price 1.05 — condition still met: price >= 1.0", "deferred": True},
    ]
    text = engine.render_alert_text(alerts)
    lines = text.splitlines()
    assert lines[0] == "Market alerts: 3 alert(s) (1 triggered, 1 resolved, 1 still triggered)"
    assert lines[1].startswith("- [TRIGGERED] BTC-USD")
    assert lines[2].startswith("- [RESOLVED] AAPL")
    assert lines[3].startswith("- [STILL TRIGGERED — held during quiet hours] EUR/USD")

    many = [{"type": "triggered", "message": f"m{i}", "deferred": False} for i in range(55)]
    text = engine.render_alert_text(many)
    assert text.splitlines()[-1] == "...and 5 more."
    assert len(text.splitlines()) == 1 + 50 + 1


def test_make_alert_uses_rule_or_watch_label(engine):
    rule = make_rule("price_above", {"threshold": 49000}, label="BTC breakout", watch_label="Bitcoin")
    alert = engine.make_alert(rule, ev(), "triggered", NOW_ISO)
    assert alert["message"].startswith("BTC breakout (BTC-USD) —")
    assert alert["label"] == "BTC breakout"
    rule2 = make_rule("price_above", {"threshold": 49000}, label="", watch_label="Bitcoin")
    alert2 = engine.make_alert(rule2, ev(), "triggered", NOW_ISO)
    assert alert2["message"].startswith("Bitcoin (BTC-USD) —")
