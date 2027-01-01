"""Offline service tests: watch/rule management and alerts_check flows with fixtures."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from conftest import (
    CLOCK,
    COINBASE_CANDLES,
    COINBASE_TICKER,
    ECB,
    FINNHUB_QUOTE,
    FRANKFURTER,
    KRAKEN_OHLC,
    KRAKEN_TICKER,
    TWELVEDATA_HISTORY,
    TWELVEDATA_QUOTE,
    DenyDbPolicy,
    coinbase_candles_route,
    coinbase_ticker_route,
    fixture_json,
    fixture_text,
    json_response,
    kraken_ohlc_route,
    kraken_ticker_route,
    submodule,
    text_response,
)
from hermes_sdk import HttpError


def at(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp()


def kraken_ohlc_from_candles(fixture_name: str) -> dict:
    rows = fixture_json(fixture_name)
    data = []
    for row in rows:
        stamp, low, high, open_, close, volume = row
        data.append([stamp, str(open_), str(high), str(low), str(close), str(close), str(volume), 10])
    return {"error": [], "result": {"XXBTZUSD": data, "last": rows[-1][0]}}


def ticker_payload(price, *, bid=None, ask=None, time="2026-12-31T20:45:00Z"):
    return {
        "price": str(price),
        "bid": str(bid if bid is not None else price),
        "ask": str(ask if ask is not None else price),
        "volume": "1000",
        "time": time,
    }


def add_watch(service, symbol, **kwargs):
    return service.add_watch(symbol, **kwargs)["watch"]


def add_rule(service, symbol, rule_type, params, **kwargs):
    return service.add_rule(
        rule_type=rule_type, params_raw=params, symbol=symbol, **kwargs
    )["rule"]


# ── watches ────────────────────────────────────────────────────────────────────


def test_watch_add_list_duplicate_remove(build_service):
    service, _, _ = build_service()
    created = service.add_watch("btc", label="Bitcoin")
    assert created["created"] is True
    watch = created["watch"]
    assert watch["symbol"] == "BTC-USD" and watch["asset_class"] == "crypto"
    assert watch["label"] == "Bitcoin"

    again = service.add_watch("BTC-USD", label="BTC")
    assert again["created"] is False and again["watch"]["id"] == watch["id"]
    assert again["watch"]["label"] == "BTC"

    fx = add_watch(service, "eurusd", label="Euro")
    assert fx["symbol"] == "EUR/USD" and fx["asset_class"] == "fx"
    eq = add_watch(service, "aapl")
    assert eq["symbol"] == "AAPL" and eq["asset_class"] == "equity"

    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000})

    watches = service.list_watches()
    assert [item["symbol"] for item in watches] == ["BTC-USD", "EUR/USD", "AAPL"]
    btc = watches[0]
    assert btc["rule_count"] == 1 and btc["enabled_rules"] == 1

    removed = service.remove_watch(symbol="EURUSD")
    assert removed["removed"]["symbol"] == "EUR/USD" and removed["rules_removed"] == 0
    removed = service.remove_watch(watch_id=watch["id"])
    assert removed["removed"]["symbol"] == "BTC-USD" and removed["rules_removed"] == 1
    assert [item["symbol"] for item in service.list_watches()] == ["AAPL"]

    with pytest.raises(submodule("service").AlertsError) as info:
        service.remove_watch(symbol="NOPE-USD")
    assert info.value.reason == "not_found"


def test_watch_validation(build_service):
    service, _, _ = build_service()
    with pytest.raises(ValueError):
        service.add_watch("")
    with pytest.raises(ValueError):
        service.add_watch("AAPL", label="x" * 200)


# ── rules ──────────────────────────────────────────────────────────────────────


def test_rule_add_list_update_remove(build_service):
    service, _, _ = build_service(settings={"default_cooldown_minutes": 15})
    add_watch(service, "BTC-USD")
    rule = add_rule(service, "BTC-USD", "price_above", {"threshold": 49000}, label="breakout")
    assert rule["type"] == "price_above" and rule["symbol"] == "BTC-USD"
    assert rule["cooldown_minutes"] == 15 and rule["cooldown_explicit"] is False
    assert rule["respect_quiet_hours"] is True and rule["enabled"] is True
    assert rule["state"] == "ok" and rule["condition"] == "price >= 49,000"

    explicit = add_rule(
        service, "BTC-USD", "rsi_below", {"threshold": 30},
        cooldown_minutes=5, respect_quiet_hours=False,
    )
    assert explicit["params"] == {"threshold": 30.0, "period": 14, "interval": "1d"}
    assert explicit["cooldown_minutes"] == 5 and explicit["cooldown_explicit"] is True
    assert explicit["respect_quiet_hours"] is False

    listed = service.list_rules(symbol="BTC-USD")
    assert [item["id"] for item in listed] == [rule["id"], explicit["id"]]
    assert service.list_rules() == listed

    # Simulate a triggered state, then update params and check it resets.
    with submodule("store").open_db(service.services) as conn:
        submodule("store").update_rule_fields(
            conn, rule["id"], {"state": 1, "last_alert_at": CLOCK, "last_value": 49169.18}
        )
    updated = service.update_rule(rule["id"], {"threshold": 50000, "label": "moon", "enabled": False})["rule"]
    assert updated["params"] == {"threshold": 50000.0}
    assert updated["label"] == "moon" and updated["enabled"] is False
    assert updated["state"] == "ok" and updated["last_alert_at"] is None
    assert updated["last_value"] is None
    assert "price >= 50,000" in updated["condition"]

    renamed = service.update_rule(rule["id"], {"label": "renamed"})["rule"]
    assert renamed["label"] == "renamed" and renamed["params"] == {"threshold": 50000.0}

    unchanged = service.update_rule(rule["id"], {})["rule"]
    assert unchanged["id"] == rule["id"]

    with pytest.raises(ValueError, match="does not apply"):
        service.update_rule(rule["id"], {"period": 21})
    with pytest.raises(ValueError, match="fast must be smaller"):
        add_rule(service, "BTC-USD", "sma_cross", {"fast": 50, "slow": 10})

    removed = service.remove_rule(explicit["id"])["removed"]
    assert removed["id"] == explicit["id"]
    with pytest.raises(submodule("service").AlertsError) as info:
        service.remove_rule(explicit["id"])
    assert info.value.reason == "not_found"


def test_rule_asset_validation(build_service):
    service, _, _ = build_service()
    add_watch(service, "EUR/USD")
    add_watch(service, "AAPL")
    add_watch(service, "BTC-USD")
    with pytest.raises(ValueError, match="FX watches support price_above and price_below only"):
        add_rule(service, "EUR/USD", "rsi_below", {"threshold": 30})
    with pytest.raises(ValueError, match="FX watches support price_above and price_below only"):
        add_rule(service, "EUR/USD", "pct_change_above", {"threshold": 1})
    with pytest.raises(ValueError, match="crypto watches only"):
        add_rule(service, "AAPL", "spread_above", {"threshold": 0.1})
    with pytest.raises(ValueError, match="equity history supports intervals"):
        add_rule(service, "AAPL", "rsi_below", {"threshold": 30, "interval": "6h"})
    with pytest.raises(ValueError, match="crypto history supports intervals"):
        add_rule(service, "BTC-USD", "rsi_below", {"threshold": 30, "interval": "1M"})
    assert add_rule(service, "EUR/USD", "price_below", {"threshold": 1.0})["type"] == "price_below"
    assert add_rule(service, "BTC-USD", "spread_above", {"threshold": 0.1})["type"] == "spread_above"
    assert add_rule(service, "AAPL", "rsi_below", {"threshold": 30, "interval": "4h"})["type"] == "rsi_below"
    with pytest.raises(submodule("service").AlertsError) as info:
        add_rule(service, "NOPE", "price_above", {"threshold": 1})
    assert info.value.reason == "not_found"


# ── price check flow with Coinbase fixture ─────────────────────────────────────


def test_price_rule_trigger_cooldown_repeat_resolve(build_service):
    service, http, _ = build_service(
        [coinbase_ticker_route(), kraken_ticker_route()],
        settings={"default_cooldown_minutes": 60},
    )
    add_watch(service, "BTC-USD", label="Bitcoin")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000}, label="BTC breakout")

    result = service.check()
    assert result["rules_checked"] == 1 and result["rules_evaluated"] == 1
    assert result["alerts_count"] == 1
    alert = result["alerts"][0]
    assert alert["type"] == "triggered" and alert["symbol"] == "BTC-USD"
    assert alert["label"] == "BTC breakout"
    assert "price 49,169.18" in alert["message"] and "condition met" in alert["message"]
    assert "coinbase, realtime, as of 2026-12-31T20:45:54Z" in alert["note"]
    assert alert["id"] == 1
    assert result["text"].startswith("Market alerts: 1 alert(s) (1 triggered, 0 resolved)")
    assert "- [TRIGGERED] BTC breakout (BTC-USD) — price 49,169.18" in result["text"]
    assert result["delivery"]["pushed"] is False and "does not push" in result["delivery"]["note"]
    assert result["triggered"][0]["alert_emitted"] is True
    assert result["dedupe"][0]["state"] == "triggered"
    assert result["dedupe"][0]["last_alert_type"] == "triggered"
    assert result["dedupe"][0]["last_alert_at"] == "2026-12-31T20:46:30Z"
    assert result["dedupe"][0]["next_repeat_at"] == "2026-12-31T21:46:30Z"
    assert result["errors"] == [] and result["skipped"] == []
    assert result["quiet_hours"]["active"] is False

    # 60 seconds later: still triggered, inside cooldown -> deduped, no text.
    second = service.check()
    assert second["alerts"] == [] and second["text"] == ""
    assert second["suppressed"][0]["reason"] == "cooldown"
    assert "next reminder after 2026-12-31T21:46:30Z" in second["suppressed"][0]["detail"]
    assert second["dedupe"][0]["state"] == "triggered"
    assert second["dedupe"][0]["last_alert_at"] == "2026-12-31T20:46:30Z"

    # 61 minutes later: cooldown elapsed -> still_triggered reminder.
    service._clock = lambda: CLOCK + 3660
    third = service.check()
    assert third["alerts"][0]["type"] == "still_triggered"
    assert "condition still met" in third["text"]
    assert third["dedupe"][0]["last_alert_type"] == "still_triggered"

    # Price falls below the threshold -> resolved.
    http.routes[:] = [coinbase_ticker_route(ticker_payload(48000)), kraken_ticker_route()]
    service._clock = lambda: CLOCK + 3720
    fourth = service.check()
    assert fourth["alerts"][0]["type"] == "resolved"
    assert "condition no longer met" in fourth["alerts"][0]["message"]
    assert fourth["dedupe"][0]["state"] == "ok" and fourth["triggered"] == []

    # The alert log holds all three emitted alerts, newest first.
    history = service.history()
    assert [row["type"] for row in history["alerts"]] == ["resolved", "still_triggered", "triggered"]
    assert history["alerts"][-1]["id"] == 1
    assert service.history(alert_type="triggered")["count"] == 1
    assert service.history(symbol="btc")["count"] == 3
    assert service.history(symbol="EUR/USD")["count"] == 0
    assert service.history(since_hours=2)["count"] == 3


def test_price_below_and_spread_rules(build_service):
    service, _, _ = build_service(
        [
            coinbase_ticker_route(ticker_payload(100.0, bid=99.9, ask=100.1)),
            kraken_ticker_route(),
        ]
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "price_below", {"threshold": 100})
    add_rule(service, "BTC-USD", "spread_above", {"threshold": 0.1})
    result = service.check()
    assert result["alerts_count"] == 2
    types = {alert["rule_type"]: alert for alert in result["alerts"]}
    assert types["price_below"]["value"] == 100.0
    assert "spread 0.200%" in types["spread_above"]["note"]
    assert types["spread_above"]["value"] == pytest.approx(0.2, abs=1e-6)


def test_crypto_quote_falls_back_to_kraken(build_service):
    service, http, _ = build_service(
        [("GET", COINBASE_TICKER, HttpError("coinbase down", "failed")), kraken_ticker_route()]
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000})
    result = service.check()
    assert result["alerts_count"] == 1
    assert "kraken, realtime" in result["alerts"][0]["note"]
    assert http.count("coinbase") == 1 and http.count("kraken") == 1


# ── caching ────────────────────────────────────────────────────────────────────


def test_quote_cache_avoids_refetch_and_never_serves_stale_on_failure(build_service):
    service, http, _ = build_service(
        [coinbase_ticker_route(), kraken_ticker_route()],
        settings={"quote_cache_minutes": 1, "default_cooldown_minutes": 60},
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000})

    first = service.check()
    assert first["alerts_count"] == 1
    assert http.count(COINBASE_TICKER) == 1

    service._clock = lambda: CLOCK + 30
    second = service.check()
    assert http.count(COINBASE_TICKER) == 1  # served from the 1-minute cache
    assert second["suppressed"][0]["reason"] == "cooldown"

    # Past the TTL the refresh fails: the expired cache entry is NOT used for evaluation.
    service._clock = lambda: CLOCK + 120
    http.routes[:] = [
        ("GET", COINBASE_TICKER, HttpError("coinbase down", "failed")),
        ("GET", KRAKEN_TICKER, HttpError("kraken down", "failed")),
    ]
    third = service.check()
    assert third["alerts"] == [] and third["text"] == ""
    assert third["rules_evaluated"] == 0
    assert third["skipped"][0]["reason"].startswith("quote unavailable")
    quote_errors = [error for error in third["errors"] if error["source"] == "quote"]
    assert quote_errors and "coinbase down" in quote_errors[0]["error"]
    assert "kraken down" in quote_errors[0]["error"]
    # The previous triggered state is untouched by the failed refresh.
    assert third["dedupe"][0]["state"] == "unknown"
    assert third["dedupe"][0]["last_alert_type"] == "triggered"
    assert third["dedupe"][0]["last_alert_at"] == "2026-12-31T20:46:30Z"


def test_fx_cache_uses_its_own_ttl(build_service):
    service, http, _ = build_service(
        [("GET", FRANKFURTER, json_response(fixture_json("frankfurter_latest_eur_usd.json")))],
        settings={"quote_cache_minutes": 0, "fx_cache_minutes": 360},
    )
    add_watch(service, "EUR/USD")
    add_rule(service, "EUR/USD", "price_above", {"threshold": 1.05})
    assert service.check()["alerts_count"] == 1
    service._clock = lambda: CLOCK + 60
    second = service.check()
    assert http.count("frankfurter") == 1
    assert second["suppressed"][0]["reason"] == "cooldown"


# ── quiet hours ────────────────────────────────────────────────────────────────


def test_quiet_hours_hold_and_deferred_delivery(build_service, clock):
    service, _, _ = build_service(
        [coinbase_ticker_route(), kraken_ticker_route()],
        settings={
            "quiet_hours_start": "22:00",
            "quiet_hours_end": "07:00",
            "timezone": "UTC",
        },
        clock=clock,
    )
    clock.set(at(2026, 12, 31, 23, 0))
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000})

    night = service.check()
    assert night["quiet_hours"]["active"] is True
    assert night["alerts"] == [] and night["text"] == ""
    assert night["suppressed"][0]["reason"] == "quiet_hours"
    assert night["dedupe"][0]["state"] == "pending"
    assert night["dedupe"][0]["pending_since"] == "2026-12-31T23:00:00Z"
    assert night["triggered"][0]["alert_emitted"] is False

    clock.set(at(2027, 1, 1, 6, 30))
    still_night = service.check()
    assert still_night["alerts"] == [] and still_night["suppressed"][0]["reason"] == "quiet_hours"

    clock.set(at(2027, 1, 1, 7, 1))
    morning = service.check()
    assert morning["quiet_hours"]["active"] is False
    assert morning["alerts_count"] == 1
    alert = morning["alerts"][0]
    assert alert["type"] == "triggered" and alert["deferred"] is True
    assert "held during quiet hours" in alert["message"]
    assert "[TRIGGERED — held during quiet hours]" in morning["text"]
    assert morning["dedupe"][0]["state"] == "triggered"


def test_rule_can_ignore_quiet_hours(build_service, clock):
    service, _, _ = build_service(
        [coinbase_ticker_route(), kraken_ticker_route()],
        settings={"quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "timezone": "UTC"},
        clock=clock,
    )
    clock.set(at(2026, 12, 31, 23, 0))
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000}, respect_quiet_hours=False)
    result = service.check()
    assert result["quiet_hours"]["active"] is True
    assert result["alerts_count"] == 1 and result["alerts"][0]["deferred"] is False
    assert result["suppressed"] == []


def test_pending_trigger_resolved_in_quiet_hours_is_dropped(build_service, clock):
    service, http, _ = build_service(
        [coinbase_ticker_route(), kraken_ticker_route()],
        settings={"quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "timezone": "UTC"},
        clock=clock,
    )
    clock.set(at(2026, 12, 31, 23, 0))
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000})
    assert service.check()["alerts"] == []
    http.routes[:] = [coinbase_ticker_route(ticker_payload(48000)), kraken_ticker_route()]
    clock.set(at(2027, 1, 1, 7, 5))
    result = service.check()
    assert result["alerts"] == []
    assert result["suppressed"][0]["reason"] == "pending_resolved"
    assert result["dedupe"][0]["state"] == "ok"


# ── equity keys and fallbacks ──────────────────────────────────────────────────


def test_equity_requires_a_key_and_names_the_envs(build_service):
    service, http, _ = build_service([coinbase_ticker_route()])
    add_watch(service, "AAPL")
    add_rule(service, "AAPL", "price_above", {"threshold": 300})
    result = service.check()
    assert result["rules_evaluated"] == 0 and result["alerts"] == []
    assert result["errors"][0]["symbol"] == "AAPL" and result["errors"][0]["source"] == "quote"
    error = result["errors"][0]["error"]
    assert "no equity quote provider is configured" in error
    for env in (
        "EVA_FINANCE_FINNHUB_API_KEY",
        "EVA_FINANCE_TWELVE_DATA_API_KEY",
        "EVA_FINANCE_FMP_API_KEY",
        "EVA_FINANCE_ALPHA_VANTAGE_API_KEY",
    ):
        assert env in error
    assert "see errors" in result["skipped"][0]["reason"]
    assert http.requests == []


def test_equity_finnhub_quote_pct_rule_and_key_handling(build_service):
    service, http, _ = build_service(
        [("GET", FINNHUB_QUOTE, json_response(fixture_json("finnhub_quote_aapl.json")))],
        secrets={"EVA_FINANCE_FINNHUB_API_KEY": "fh-secret-key"},
    )
    add_watch(service, "AAPL", label="Apple")
    add_rule(service, "AAPL", "pct_change_below", {"threshold": -0.5})
    add_rule(service, "AAPL", "price_above", {"threshold": 300})
    result = service.check()
    assert result["rules_checked"] == 2 and result["rules_evaluated"] == 2
    assert result["alerts_count"] == 2
    for alert in result["alerts"]:
        assert "finnhub, realtime, as of 2026-12-31T20:41:00Z" in alert["note"]
    pct_alert = next(a for a in result["alerts"] if a["rule_type"] == "pct_change_below")
    assert pct_alert["value"] == pytest.approx(-0.8015)
    assert "day change -0.80%" in pct_alert["note"]
    assert "fh-secret-key" in http.urls()[0]
    # The key never appears in the result text or history.
    assert "fh-secret-key" not in repr(result)
    assert "fh-secret-key" not in repr(service.history())


def test_equity_quote_fallback_to_twelvedata_and_52w_from_quote(build_service):
    service, http, _ = build_service(
        [
            ("GET", FINNHUB_QUOTE, HttpError("finnhub down", "failed")),
            ("GET", TWELVEDATA_QUOTE, json_response(fixture_json("twelvedata_quote_aapl.json"))),
        ],
        secrets={"EVA_FINANCE_FINNHUB_API_KEY": "k1", "EVA_FINANCE_TWELVE_DATA_API_KEY": "k2"},
    )
    add_watch(service, "AAPL")
    add_rule(service, "AAPL", "high_52w", {})
    add_rule(service, "AAPL", "low_52w", {})
    result = service.check()
    assert result["alerts_count"] == 0 and result["errors"] == []
    assert result["rules_evaluated"] == 2
    # The quote carries both 52-week bounds, so no history endpoint is requested.
    assert http.count("twelvedata.com/time_series") == 0
    assert http.count("finnhub.io") == 1 and http.count("twelvedata.com/quote") == 1
    notes = [row["last_note"] for row in result["dedupe"]]
    assert any("52-week high 360.82999" in note for note in notes)
    assert any("52-week low 243.42" in note for note in notes)
    assert all("twelvedata, realtime" in note for note in notes)


def test_equity_quote_fallback_to_fmp_and_alpha_vantage(build_service):
    service, http, _ = build_service(
        [
            ("GET", FINNHUB_QUOTE, HttpError("finnhub down", "failed")),
            ("GET", TWELVEDATA_QUOTE, HttpError("twelvedata down", "failed")),
            ("GET", "financialmodelingprep.com/stable/quote", json_response(fixture_json("fmp_quote_aapl.json"))),
        ],
        secrets={
            "EVA_FINANCE_FINNHUB_API_KEY": "k1",
            "EVA_FINANCE_TWELVE_DATA_API_KEY": "k2",
            "EVA_FINANCE_FMP_API_KEY": "k3",
        },
    )
    add_watch(service, "AAPL")
    add_rule(service, "AAPL", "price_above", {"threshold": 260})
    result = service.check()
    assert result["alerts_count"] == 1
    alert = result["alerts"][0]
    assert "fmp, eod, stale, as of 2025-11-07T21:00:02Z" in alert["note"]
    assert "fmp" in alert["note"] and "eod" in alert["note"]


# ── indicator flows ────────────────────────────────────────────────────────────


def test_rsi_rule_flow_with_synthetic_candles(build_service):
    service, http, _ = build_service(
        [coinbase_ticker_route(), coinbase_candles_route("synthetic_coinbase_candles_rsi_low.json"), kraken_ticker_route()]
    )
    add_watch(service, "BTC-USD")
    rule = add_rule(service, "BTC-USD", "rsi_below", {"threshold": 30}, label="oversold")
    assert rule["params"] == {"threshold": 30.0, "period": 14, "interval": "1d"}
    result = service.check()
    assert result["alerts_count"] == 1 and result["rules_evaluated"] == 1
    alert = result["alerts"][0]
    assert alert["rule_type"] == "rsi_below"
    assert "RSI(14, 1d)" in alert["note"] and "coinbase, realtime" in alert["note"]
    assert alert["value"] is not None and alert["value"] < 20
    assert http.count(COINBASE_CANDLES) == 1
    assert "granularity=86400" in [url for url in http.urls() if "candles" in url][0]

    second = service.check()
    assert second["alerts"] == [] and second["suppressed"][0]["reason"] == "cooldown"


def test_sma_cross_flow_events_dedupe(build_service):
    service, _, _ = build_service(
        [
            coinbase_ticker_route(ticker_payload(105.3268653371625)),
            coinbase_candles_route("synthetic_coinbase_candles_golden_cross.json"),
            kraken_ticker_route(),
        ]
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "sma_cross", {"fast": 3, "slow": 8, "direction": "golden"})
    result = service.check()
    assert result["alerts_count"] == 1
    alert = result["alerts"][0]
    assert "SMA(3) crossed above SMA(8)" in alert["note"]
    assert "golden cross" in alert["condition"]
    assert result["dedupe"][0]["state"] == "triggered"
    assert result["dedupe"][0]["next_repeat_at"] is None

    service._clock = lambda: CLOCK + 7200
    second = service.check()
    assert second["alerts"] == [] and second["text"] == ""
    assert second["suppressed"][0]["reason"] == "dedupe_event"
    assert "already alerted" in second["suppressed"][0]["detail"]
    assert second["dedupe"][0]["state"] == "triggered"


def test_volume_spike_flow(build_service):
    service, _, _ = build_service(
        [
            coinbase_ticker_route(ticker_payload(100)),
            coinbase_candles_route("synthetic_coinbase_candles_volume_spike.json"),
            kraken_ticker_route(),
        ]
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "volume_spike", {"multiplier": 3.0, "avg_period": 20})
    result = service.check()
    assert result["alerts_count"] == 1
    assert result["alerts"][0]["value"] == 5.0
    assert "5.00x" in result["alerts"][0]["note"]


def test_52w_high_prefers_kraken_long_history(build_service):
    service, http, _ = build_service(
        [
            coinbase_ticker_route(),
            ("GET", KRAKEN_OHLC, json_response(kraken_ohlc_from_candles("synthetic_coinbase_candles_52w_high.json"))),
        ]
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "high_52w", {})
    result = service.check()
    assert result["alerts_count"] == 1
    alert = result["alerts"][0]
    assert "52-week high 47,470" in alert["note"] and "kraken" in alert["note"]
    assert "covering 3" in alert["note"]
    assert http.count("kraken.com/0/public/OHLC") == 1
    assert http.count("coinbase.com/products/BTC-USD/candles") == 0
    assert "interval=1440" in [url for url in http.urls() if "kraken" in url][0]


def test_52w_high_skips_when_only_300_days_available(build_service):
    # Coinbase returns at most 300 recent daily candles; 300 days is not a 52-week window.
    coinbase_300 = fixture_json("synthetic_coinbase_candles_52w_high.json")[-300:]
    service, http, _ = build_service(
        [
            coinbase_ticker_route(),
            ("GET", KRAKEN_OHLC, HttpError("kraken down", "failed")),
            ("GET", COINBASE_CANDLES, json_response(coinbase_300)),
        ]
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "high_52w", {})
    result = service.check()
    assert result["alerts"] == [] and result["text"] == ""
    assert result["rules_evaluated"] == 0
    assert result["skipped"] and "days available" in result["skipped"][0]["reason"]
    assert "only 300 days available" in result["skipped"][0]["reason"]
    assert http.count(COINBASE_CANDLES) == 1


def test_crypto_pct_change_derived_from_daily_bars(build_service):
    service, http, _ = build_service(
        [
            coinbase_ticker_route(ticker_payload(115, time="2026-12-31T20:45:00Z")),
            coinbase_candles_route("synthetic_coinbase_candles_pct_change.json"),
            kraken_ticker_route(),
        ]
    )
    add_watch(service, "BTC-USD")
    add_rule(service, "BTC-USD", "pct_change_above", {"threshold": 4})
    result = service.check()
    assert result["alerts_count"] == 1
    alert = result["alerts"][0]
    assert alert["value"] == pytest.approx(4.545455, abs=1e-4)
    assert "derived from coinbase daily closes" in alert["note"]
    assert http.count(COINBASE_CANDLES) == 1


def test_equity_rsi_flow_with_twelvedata_history(build_service):
    service, http, _ = build_service(
        [
            ("GET", TWELVEDATA_QUOTE, json_response(fixture_json("twelvedata_quote_aapl.json"))),
            ("GET", TWELVEDATA_HISTORY, json_response(fixture_json("synthetic_twelvedata_time_series_aapl.json"))),
        ],
        secrets={"EVA_FINANCE_TWELVE_DATA_API_KEY": "td-key"},
    )
    add_watch(service, "AAPL")
    add_rule(service, "AAPL", "rsi_below", {"threshold": 30, "period": 14, "interval": "1d"})
    result = service.check()
    assert result["alerts_count"] == 1 and result["errors"] == []
    alert = result["alerts"][0]
    assert "RSI(14, 1d) 7.84" in alert["note"]
    assert "price 337.34, twelvedata, eod, latest bar 2026-12-31T00:00:00Z" in alert["note"]
    assert alert["value"] == pytest.approx(7.84, abs=0.01)
    history_url = next(url for url in http.urls() if "time_series" in url)
    assert "interval=1day" in history_url and "outputsize=33" in history_url
    assert "symbol=AAPL" in history_url and "apikey=td-key" in history_url
    assert "td-key" not in repr(result)


# ── FX flows ───────────────────────────────────────────────────────────────────


def test_fx_price_rule_and_ecb_fallback(build_service):
    service, http, _ = build_service(
        [("GET", FRANKFURTER, json_response(fixture_json("frankfurter_latest_eur_usd.json")))]
    )
    add_watch(service, "EUR/USD", label="Euro")
    add_rule(service, "EUR/USD", "price_above", {"threshold": 1.05})
    result = service.check()
    assert result["alerts_count"] == 1
    alert = result["alerts"][0]
    assert alert["value"] == 1.0585
    assert "frankfurter, eod, as of 2026-12-31T00:00:00Z" in alert["note"]
    assert "day change" not in alert["note"]

    service2, http2, _ = build_service(
        [
            ("GET", FRANKFURTER, HttpError("frankfurter down", "failed")),
            ("GET", ECB, text_response(fixture_text("ecb_daily.xml"), 200, "application/xml")),
        ]
    )
    add_watch(service2, "EUR/USD")
    add_rule(service2, "EUR/USD", "price_below", {"threshold": 1.06})
    result2 = service2.check()
    assert result2["alerts_count"] == 1
    assert "ecb, eod" in result2["alerts"][0]["note"]
    assert http2.count("ecb.europa.eu") == 1


# ── per-symbol errors, filters, disabling, updates ─────────────────────────────


def test_per_symbol_error_does_not_stop_other_watches(build_service):
    service, http, _ = build_service(
        [
            ("GET", COINBASE_TICKER, HttpError("coinbase down", "failed")),
            ("GET", "api.kraken.com/0/public/Ticker", HttpError("kraken down", "failed")),
            ("GET", FRANKFURTER, json_response(fixture_json("frankfurter_latest_eur_usd.json"))),
        ]
    )
    add_watch(service, "BTC-USD")
    add_watch(service, "EUR/USD")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 1})
    add_rule(service, "EUR/USD", "price_above", {"threshold": 1})
    result = service.check()
    assert result["rules_checked"] == 2 and result["rules_evaluated"] == 1
    assert result["alerts_count"] == 1 and result["alerts"][0]["symbol"] == "EUR/USD"
    assert any(error["symbol"] == "BTC-USD" and "coinbase down" in error["error"] for error in result["errors"])
    assert result["skipped"][0]["symbol"] == "BTC-USD"
    assert "BTC-USD" not in result["text"]


def test_symbol_filter_only_checks_that_watch(build_service):
    service, http, _ = build_service(
        [
            coinbase_ticker_route(),
            kraken_ticker_route(),
            ("GET", FRANKFURTER, json_response(fixture_json("frankfurter_latest_eur_usd.json"))),
        ]
    )
    add_watch(service, "BTC-USD")
    add_watch(service, "EUR/USD")
    add_rule(service, "BTC-USD", "price_above", {"threshold": 49000})
    add_rule(service, "EUR/USD", "price_above", {"threshold": 1.05})
    result = service.check("EUR/USD")
    assert result["watches_checked"] == 1 and result["rules_checked"] == 1
    assert result["alerts_count"] == 1 and result["alerts"][0]["symbol"] == "EUR/USD"
    assert result["filter"] == {"symbol": "EUR/USD"}
    assert http.count("coinbase") == 0
    # The BTC rule was not evaluated and has no state/timestamp.
    btc_rule = service.list_rules(symbol="BTC-USD")[0]
    assert btc_rule["last_checked_at"] is None

    with pytest.raises(submodule("service").AlertsError) as info:
        service.check("NOPE")
    assert info.value.reason == "not_found"


def test_disabled_rule_is_not_evaluated_and_update_resets_state(build_service):
    service, http, _ = build_service(
        [coinbase_ticker_route(), kraken_ticker_route()]
    )
    add_watch(service, "BTC-USD")
    rule = add_rule(service, "BTC-USD", "price_above", {"threshold": 49000})
    assert service.check()["alerts_count"] == 1
    http.routes[:] = [coinbase_ticker_route(ticker_payload(48000)), kraken_ticker_route()]
    service._clock = lambda: CLOCK + 60
    assert service.check()["alerts"][0]["type"] == "resolved"

    # Change the threshold while the state is ok -> next check starts fresh.
    service.update_rule(rule["id"], {"threshold": 47000})
    http.routes[:] = [coinbase_ticker_route(ticker_payload(48000)), kraken_ticker_route()]
    service._clock = lambda: CLOCK + 120
    assert service.check()["alerts"][0]["type"] == "triggered"

    # Disable the rule: nothing is evaluated, no alerts.
    service.update_rule(rule["id"], {"enabled": False})
    service._clock = lambda: CLOCK + 200
    result = service.check()
    assert result["rules_checked"] == 0 and result["alerts"] == []
    assert result["watches_checked"] == 0


def test_check_with_no_rules_returns_empty_result(build_service):
    service, http, _ = build_service()
    assert service.check() == {
        "checked_at": "2026-12-31T20:46:30Z",
        "quiet_hours": submodule("util").quiet_hours_state(CLOCK, "", "", "UTC"),
        "settings": {"default_cooldown_minutes": 60, "timezone": "UTC"},
        "watches_checked": 0,
        "rules_checked": 0,
        "rules_evaluated": 0,
        "alerts_count": 0,
        "alerts": [],
        "triggered": [],
        "dedupe": [],
        "suppressed": [],
        "skipped": [],
        "errors": [],
        "text": "",
        "delivery": {"pushed": False, "note": submodule("service").DELIVERY_NOTE},
    }
    assert http.requests == []


def test_policy_denial_surfaces_as_store_error(build_service):
    service, _, _ = build_service(policy=DenyDbPolicy())
    with pytest.raises(submodule("store").StoreError) as info:
        service.check()
    assert info.value.reason == "policy"


# ── schedule and provider status ──────────────────────────────────────────────


def test_schedule_spec_prints_recommended_cron_job(build_service):
    service, _, _ = build_service(settings={"deliver": "telegram"})
    spec = service.schedule_spec()
    assert spec["name"] == "market-alerts-check"
    assert spec["schedule"] == "15m" and spec["minutes"] == 15
    assert spec["deliver"] == "telegram" and spec["deliver_label"] == "telegram"
    assert "alerts_check" in spec["prompt"] and "[SILENT]" in spec["prompt"]
    assert "eva cron create 15m" in spec["command"]
    assert "--name market-alerts-check" in spec["command"]
    assert "--deliver telegram" in spec["command"]
    assert "--no-wrap-response" in spec["command"]
    assert "does not push notifications" in spec["note"]

    custom = service.schedule_spec(minutes=30, deliver="discord")
    assert custom["schedule"] == "30m" and custom["deliver"] == "discord"
    assert "--deliver discord" in custom["command"]

    plain = service.schedule_spec(minutes=5, deliver="")
    assert plain["deliver"] == "telegram"  # empty override falls back to the deliver setting

    no_target_service, _, _ = build_service()
    no_target = no_target_service.schedule_spec()
    assert no_target["deliver"] is None or no_target["deliver"] == ""
    assert "--deliver" not in no_target["command"]

    with pytest.raises(ValueError):
        service.schedule_spec(minutes=0)
    with pytest.raises(ValueError):
        service.schedule_spec(minutes=5000)


def test_provider_status_reflects_configured_keys(build_service):
    service, _, _ = build_service(secrets={"EVA_FINANCE_FINNHUB_API_KEY": "k", "EVA_FINANCE_FMP_API_KEY": "k"})
    status = {row["id"]: row for row in service.provider_status()}
    assert status["coinbase"]["configured"] is True and status["coinbase"]["key_env"] is None
    assert status["kraken"]["configured"] is True
    assert status["frankfurter"]["delay"] == "eod" and status["ecb"]["delay"] == "eod"
    assert status["finnhub"]["configured"] is True
    assert status["fmp"]["configured"] is True
    assert status["twelvedata"]["configured"] is False
    assert status["alphavantage"]["configured"] is False
    assert status["fmp"]["key_env"] == "EVA_FINANCE_FMP_API_KEY"
