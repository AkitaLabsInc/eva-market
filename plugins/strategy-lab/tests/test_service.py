"""Tests for StrategyLabService: backtest flows, data routing, cache, settings and the
saved-strategy tools (service.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import (
    CLOCK,
    KEY_TWELVE,
    DenyReadPolicy,
    DenyWritePolicy,
    FakeHttp,
    coinbase_paged_route,
    equity_route,
    fixture_path,
    json_response,
    kraken_route,
    submodule,
)

STATE_YAML = """\
version: 1
name: state_trend
indicators:
  fast: {type: sma, period: 5}
  slow: {type: sma, period: 15}
entry: {left: fast, op: ">", right: slow}
exit: {left: fast, op: "<", right: slow}
"""


def csv_backtest(service, **kwargs):
    defaults = {
        "strategy": "ma_cross",
        "data_path": fixture_path("synthetic_daily.csv"),
        "fees_bps": 10.0,
        "slippage_bps": 5.0,
        "initial_cash": 10_000.0,
    }
    defaults.update(kwargs)
    return service.backtest(**defaults)


# ── listing and strategy resolution ───────────────────────────────────────────


def test_list_strategies_templates_and_schema(build_service):
    service, http, _ = build_service()
    data = service.list_strategies()
    names = [item["name"] for item in data["templates"]]
    assert names == ["buy_hold", "ma_cross", "ma_trend", "rsi_mean_reversion", "dual_momentum"]
    assert all(item["yaml"].startswith("version: 1") for item in data["templates"])
    assert data["saved"] == [] and data["saved_count"] == 0
    schema = data["schema"]
    assert schema["version"] == 1
    assert "indicators" in schema and "rules" in schema and "risk" in schema
    assert "risk_off" in schema["top_level_keys"]
    assert set(schema["indicators"]["types"]) == {"sma", "ema", "rsi", "roc", "atr"}
    assert data["execution_model"]["signal_timing"].startswith("rules are evaluated on the closed bar")
    assert "hypothetical" in data["execution_model"]["disclaimer"]
    assert "sharpe" in data["objectives"]
    assert data["warnings"] == []

    no_yaml = service.list_strategies(include_yaml=False)
    assert all("yaml" not in item for item in no_yaml["templates"])


def test_resolve_strategy_template_saved_and_inline(build_service):
    service, http, _ = build_service()
    resolved = service.resolve_strategy("ma_cross")
    assert resolved.source == "template" and resolved.name == "ma_cross"
    assert resolved.strategy.indicators["fast"].period == 20

    inline = service.resolve_strategy(yaml_text=STATE_YAML)
    assert inline.source == "inline" and inline.name == "state_trend"

    unnamed = service.resolve_strategy(yaml_text="entry: {always: true}\n")
    assert unnamed.name == "inline"

    service.save_strategy("my_state", STATE_YAML.replace("name: state_trend\n", ""))
    saved = service.resolve_strategy("my_state")
    assert saved.source == "saved" and saved.name == "my_state"
    assert "state_trend" not in saved.name


def test_resolve_strategy_argument_errors(build_service):
    service, _, _ = build_service()
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.resolve_strategy()
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.resolve_strategy("ma_cross", "entry: {always: true}")
    assert "not both" in str(excinfo.value)
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.resolve_strategy("does_not_exist")
    assert excinfo.value.reason == "unknown_strategy"
    assert "buy_hold" in str(excinfo.value)


# ── backtest over CSV: full result shape ──────────────────────────────────────


def test_backtest_csv_template_full_result(build_service):
    service, http, _ = build_service()
    result = csv_backtest(service)
    assert http.requests == []
    assert result["symbol"] == "synthetic_daily"
    assert result["generated_at"] == "2027-01-01T02:30:00Z"

    strategy = result["strategy"]
    assert strategy["source"] == "template" and strategy["name"] == "ma_cross"
    assert "cross_above" in strategy["yaml"]
    assert strategy["summary"]["warmup_bars"] == 50
    assert [ind["id"] for ind in strategy["summary"]["indicators"]] == ["fast", "slow"]

    data = result["data"]
    assert data["source"] == "csv" and data["delay"] == "n/a"
    assert data["bars"] == 260 and data["interval"] == "1d"
    assert data["first_bar"] == "2026-01-01" and data["last_bar"] == "2026-09-17"
    assert data["cache"] == "none" and data["stale"] is False
    assert data["fetched_at"] is None
    assert result["risk_off_data"] is None

    costs = result["costs"]
    assert costs["fees_bps"] == 10.0 and costs["slippage_bps"] == 5.0
    assert costs["initial_cash"] == 10_000.0
    assert costs["total_fees"] == pytest.approx(result["metrics"]["total_fees"])
    assert costs["total_costs"] == pytest.approx(costs["total_fees"] + costs["total_slippage"])
    assert costs["total_fees"] > 0 and costs["total_slippage"] > 0

    metrics = result["metrics"]
    for key in (
        "total_return", "total_return_percent", "cagr", "annualized_volatility", "sharpe",
        "sortino", "calmar", "max_drawdown", "max_drawdown_peak_date",
        "max_drawdown_trough_date", "max_drawdown_recovery_date", "hit_rate", "profit_factor",
        "exposure", "primary_exposure", "risk_off_exposure", "turnover", "turnover_per_year",
        "trade_count", "fill_count", "initial_equity", "final_equity", "total_fees",
        "total_slippage", "total_costs", "years", "periods_per_year",
    ):
        assert key in metrics, key
    assert metrics["initial_equity"] == 10_000.0
    assert metrics["final_equity"] == pytest.approx(result["equity_summary"]["final_equity"])
    assert metrics["total_return"] == pytest.approx(metrics["final_equity"] / 10_000.0 - 1.0)
    assert metrics["trade_count"] == 2
    assert metrics["fill_count"] == len(result["fills"])
    assert metrics["years"] == pytest.approx(259 / 365.25)
    assert metrics["periods_per_year"] == pytest.approx(259 / metrics["years"])
    assert 0 < metrics["exposure"] <= 1

    summary = result["equity_summary"]
    assert summary["initial_equity"] == 10_000.0
    assert summary["bars"] == 260
    assert summary["start_date"] == "2026-01-01" and summary["end_date"] == "2026-09-17"
    assert summary["first_fill_date"] == result["fills"][0]["date"]
    assert summary["last_fill_date"] == result["fills"][-1]["date"]

    assert len(result["trades"]) == 2 and result["trade_count"] == 2
    assert result["trades_truncated"] is False and result["fills_truncated"] is False
    trade = result["trades"][0]
    for key in ("asset", "entry_date", "exit_date", "entry_price", "exit_price", "units", "pnl",
                "return", "return_percent", "bars_held", "entry_reason", "exit_reason", "fees"):
        assert key in trade, key
    fill = result["fills"][0]
    for key in ("index", "date", "asset", "side", "open", "price", "units", "notional", "fee",
                "slippage_cost", "cash_after", "reason"):
        assert key in fill, key
    assert result["assumptions"] and any("closed bars only" in item for item in result["assumptions"])
    assert any("survivorship" in item for item in result["assumptions"])
    assert result["warnings"]  # short period / few trades warning on a 260-bar backtest
    assert "equity_curve" not in result


def test_backtest_inline_yaml_and_symbol_label(build_service):
    service, _, _ = build_service()
    result = service.backtest(
        symbol="SYNTH",
        yaml_text=STATE_YAML,
        data_path=fixture_path("synthetic_daily.csv"),
        fees_bps=0.0,
        slippage_bps=0.0,
        initial_cash=5_000.0,
    )
    assert result["symbol"] == "SYNTH"
    assert result["strategy"]["source"] == "inline" and result["strategy"]["name"] == "state_trend"
    assert result["strategy"]["yaml"] == STATE_YAML
    assert result["costs"]["fees_bps"] == 0.0 and result["costs"]["total_fees"] == 0.0
    assert result["metrics"]["initial_equity"] == 5_000.0
    assert result["metrics"]["trade_count"] >= 1
    assert result["metrics"]["total_fees"] == 0.0 and result["metrics"]["total_slippage"] == 0.0


def test_backtest_include_flags_and_max_rows(build_service):
    service, _, _ = build_service()
    full = csv_backtest(service)
    assert full["trade_count"] == 2 and full["fill_count"] == 5

    no_lists = csv_backtest(service, include_trades=False, include_fills=False)
    assert no_lists["trades"] == [] and no_lists["fills"] == []
    assert no_lists["trade_count"] == 2 and no_lists["fill_count"] == 5
    assert no_lists["metrics"]["trade_count"] == 2

    limited = csv_backtest(service, max_rows=1)
    assert len(limited["trades"]) == 1 and limited["trades_truncated"] is True
    assert len(limited["fills"]) == 1 and limited["fills_truncated"] is True
    assert limited["metrics"]["trade_count"] == 2
    assert limited["metrics"]["fill_count"] == 5

    with_curve = csv_backtest(service, include_equity_curve=True)
    curve = with_curve["equity_curve"]
    assert len(curve) == 260
    assert curve[0]["date"] == "2026-01-01" and curve[0]["equity"] == pytest.approx(10_000.0)
    assert curve[-1]["equity"] == pytest.approx(with_curve["equity_summary"]["final_equity"])
    assert all(item["position"] in ("flat", "primary", "risk_off") for item in curve)


def test_backtest_argument_validation(build_service):
    service, _, _ = build_service()
    errors = submodule("errors")
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(symbol="BTC-USD", data_path=None)
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(data_path=fixture_path("synthetic_daily.csv"), strategy="ma_cross", yaml_text=STATE_YAML)
    assert "not both" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(data_path=fixture_path("synthetic_daily.csv"), strategy="ma_cross", fees_bps=-1)
    assert "fees_bps" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(data_path=fixture_path("synthetic_daily.csv"), strategy="ma_cross", initial_cash=0)
    assert "initial_cash" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(data_path=fixture_path("synthetic_daily.csv"), strategy="ma_cross", max_rows=0)
    assert "max_rows" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(data_path=fixture_path("synthetic_daily.csv"), strategy="ma_cross", max_bars=10)
    assert "max_bars" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(data_path=fixture_path("nope.csv"), strategy="ma_cross")
    assert excinfo.value.reason == "no_data"
    with pytest.raises(errors.StrategyError) as excinfo:
        service.backtest(
            data_path=fixture_path("synthetic_daily.csv"),
            yaml_text="version: 2\nentry: {always: true}\n",
        )
    assert excinfo.value.reason == "invalid_strategy"


def test_backtest_warns_when_history_is_shorter_than_warmup(build_service):
    service, _, _ = build_service()
    result = service.backtest(
        strategy="ma_trend",
        data_path=fixture_path("synthetic_daily.csv"),
        max_bars=60,
    )
    assert result["data"]["bars"] == 60
    assert result["metrics"]["trade_count"] == 0
    assert any("warm-up" in warning for warning in result["warnings"])


# ── crypto data through the service ───────────────────────────────────────────


def test_backtest_coinbase_with_cache(build_service):
    service, http, _ = build_service(routes=[coinbase_paged_route()])
    result = service.backtest(symbol="BTC-USD", strategy="ma_cross", max_bars=150)
    data = result["data"]
    assert data["source"] == "coinbase" and data["delay"] == "realtime"
    assert data["symbol"] == "BTC-USD" and data["interval"] == "1d"
    assert data["bars"] == 150
    assert data["first_bar"] == "2026-08-04" and data["last_bar"] == "2026-12-31"
    assert data["cache"] == "miss" and data["stale"] is False
    assert data["fetched_at"] == "2027-01-01T02:30:00Z"
    assert any("Coinbase Exchange public candles" in warning for warning in data["warnings"])
    assert http.count("/products/BTC-USD/candles") == 1

    again = service.backtest(symbol="BTC-USD", strategy="ma_cross", max_bars=150)
    assert again["data"]["cache"] == "hit"
    assert again["metrics"]["final_equity"] == pytest.approx(result["metrics"]["final_equity"])
    assert http.count("/products/BTC-USD/candles") == 1


def test_backtest_bare_crypto_base_and_pair_normalisation(build_service):
    service, http, _ = build_service(routes=[coinbase_paged_route()])
    result = service.backtest(symbol="btc/usd", strategy="buy_hold", max_bars=100)
    assert result["data"]["symbol"] == "BTC-USD"
    assert result["data"]["cache"] == "miss"
    result2 = service.backtest(symbol="BTC", strategy="buy_hold", max_bars=100)
    assert result2["data"]["symbol"] == "BTC-USD"
    assert result2["data"]["cache"] == "hit"


def test_backtest_falls_back_to_kraken(build_service):
    service, http, _ = build_service(
        routes=[
            ("GET", "/products/BTC-USD/candles", json_response({"message": "down"}, 503)),
            kraken_route(),
        ]
    )
    result = service.backtest(symbol="BTC-USD", strategy="buy_hold", max_bars=120)
    assert result["data"]["source"] == "kraken"
    assert result["data"]["label"].startswith("Kraken public OHLC")
    assert result["data"]["delay"] == "realtime"
    assert result["data"]["bars"] == 120
    assert http.count("/candles") == 1 and http.count("/OHLC") == 1


def test_cache_stale_fallback_and_expiry(tmp_path):
    from hermes_sdk.testing import FakeServices

    service_mod = submodule("service")
    http = FakeHttp([coinbase_paged_route()])
    fakes = FakeServices(
        profile_home=tmp_path,
        settings={"request_interval_ms": 0},
        http=http,
    )
    try:
        now = [CLOCK]
        service = service_mod.StrategyLabService(fakes.to_services(), clock=lambda: now[0])
        first = service.backtest(symbol="BTC-USD", strategy="buy_hold", max_bars=100)
        assert first["data"]["cache"] == "miss"
        assert http.count("/candles") == 1

        # Provider fails while the cache entry is still fresh -> cache hit, not stale.
        http.routes = [
            ("GET", "/products/BTC-USD/candles", json_response({"message": "down"}, 500)),
            ("GET", "/0/public/OHLC", json_response({"error": ["EGeneral:Temporary error"]})),
        ]
        fresh = service.backtest(symbol="BTC-USD", strategy="buy_hold", max_bars=100)
        assert fresh["data"]["cache"] == "hit" and fresh["data"]["stale"] is False

        # Expire the fresh TTL but stay inside the stale window (defaults 6h / 7d).
        now[0] = CLOCK + 7 * 3600
        stale = service.backtest(symbol="BTC-USD", strategy="buy_hold", max_bars=100)
        assert stale["data"]["cache"] == "stale" and stale["data"]["stale"] is True
        assert any("expired local cache" in warning for warning in stale["data"]["warnings"])
        assert stale["metrics"]["final_equity"] == pytest.approx(first["metrics"]["final_equity"])
        assert http.count("/candles") == 2

        # Beyond the stale window the provider failure surfaces.
        now[0] = CLOCK + 8 * 86400
        with pytest.raises(submodule("errors").StrategyError) as excinfo:
            service.backtest(symbol="BTC-USD", strategy="buy_hold", max_bars=100)
        assert excinfo.value.reason == "data_unavailable"
    finally:
        fakes.dispose()


def test_cache_can_be_disabled_by_settings(build_service):
    service, http, _ = build_service(
        routes=[coinbase_paged_route()], settings={"history_cache_ttl_seconds": 0}
    )
    service.backtest(symbol="BTC-USD", strategy="buy_hold", max_bars=100)
    service.backtest(symbol="BTC-USD", strategy="buy_hold", max_bars=100)
    assert http.count("/candles") == 2


# ── equities through the service ──────────────────────────────────────────────


def test_backtest_equity_needs_a_key(build_service):
    service, http, _ = build_service()
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.backtest(symbol="AAPL", strategy="buy_hold")
    assert excinfo.value.reason == "data_unavailable"
    assert KEY_TWELVE in str(excinfo.value)
    assert http.requests == []


def test_backtest_equity_with_twelvedata_key(build_service):
    service, http, _ = build_service(
        routes=[equity_route("twelvedata", None)], secrets={KEY_TWELVE: "td-secret"}
    )
    result = service.backtest(symbol="AAPL", strategy="buy_hold", max_bars=60)
    data = result["data"]
    assert data["source"] == "twelvedata" and data["delay"] == "eod"
    assert data["bars"] == 45
    assert data["first_bar"] == "2026-01-01" and data["last_bar"] == "2026-02-14"
    assert "Twelve Data" in data["label"]
    assert http.requests[0]["params"]["apikey"] == ["td-secret"]

    again = service.backtest(symbol="AAPL", strategy="buy_hold", max_bars=60)
    assert again["data"]["cache"] == "hit"
    assert http.count("/time_series") == 1


def test_backtest_equity_weekly(build_service):
    service, http, _ = build_service(
        routes=[equity_route("twelvedata", None)], secrets={KEY_TWELVE: "td-secret"}
    )
    result = service.backtest(symbol="SPY", strategy="buy_hold", interval="1w", max_bars=60)
    assert result["data"]["interval"] == "1w"
    assert 5 <= result["data"]["bars"] <= 8
    assert any("Weekly bars aggregated" in warning for warning in result["data"]["warnings"])


def test_backtest_equity_rejects_intraday(build_service):
    service, _, _ = build_service(secrets={KEY_TWELVE: "td-secret"})
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.backtest(symbol="AAPL", strategy="buy_hold", interval="1h")
    assert excinfo.value.reason == "invalid_arguments"
    assert "1d, 1w" in str(excinfo.value)


# ── risk-off alignment ────────────────────────────────────────────────────────


def test_dual_momentum_with_csv_risk_off(build_service):
    service, http, _ = build_service()
    result = service.backtest(
        strategy="dual_momentum",
        symbol="SYN",
        data_path=fixture_path("synthetic_daily.csv"),
        risk_off_data_path=fixture_path("synthetic_risk_off.csv"),
        fees_bps=10.0,
        slippage_bps=5.0,
    )
    risk_off = result["risk_off_data"]
    assert risk_off["symbol"] == "AGG"
    assert risk_off["source"] == "csv"
    assert risk_off["bars"] == 260 and risk_off["aligned_bars"] == 260
    assert risk_off["first_bar"] == "2026-01-01" and risk_off["last_bar"] == "2026-09-17"
    assert result["strategy"]["summary"]["risk_off_symbol"] == "AGG"
    fills = result["fills"]
    assert any(fill["asset"] == "risk_off" for fill in fills)
    assert any(fill["reason"] == "rotate_to_risk_off" for fill in fills)
    assert any(fill["reason"] == "rotate_to_primary" for fill in fills)
    assert result["metrics"]["risk_off_exposure"] > 0
    assert result["metrics"]["primary_exposure"] > 0
    assert result["metrics"]["exposure"] == pytest.approx(
        result["metrics"]["primary_exposure"] + result["metrics"]["risk_off_exposure"]
    )
    assert result["notes"] == []


def test_risk_off_symbol_override(build_service):
    service, _, _ = build_service()
    result = service.backtest(
        strategy="dual_momentum",
        symbol="SYN",
        data_path=fixture_path("synthetic_daily.csv"),
        risk_off_data_path=fixture_path("synthetic_risk_off.csv"),
        risk_off_symbol="tlt",
    )
    assert result["risk_off_data"]["symbol"] == "TLT"
    assert result["strategy"]["summary"]["risk_off_symbol"] == "TLT"


def test_risk_off_requires_csv_arguments(build_service):
    service, _, _ = build_service()
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.backtest(
            strategy="dual_momentum", data_path=fixture_path("synthetic_daily.csv")
        )
    assert excinfo.value.reason == "invalid_arguments"
    assert "risk_off_data_path" in str(excinfo.value)

    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.backtest(
            strategy="ma_cross",
            data_path=fixture_path("synthetic_daily.csv"),
            risk_off_symbol="TLT",
        )
    assert "no 'risk_off' block" in str(excinfo.value)

    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.backtest(
            strategy="ma_cross",
            data_path=fixture_path("synthetic_daily.csv"),
            risk_off_data_path=fixture_path("synthetic_risk_off.csv"),
        )
    assert "no 'risk_off' block" in str(excinfo.value)


def test_risk_off_alignment_drops_and_notes(build_service, tmp_path):
    service, _, _ = build_service()
    rows = Path(fixture_path("synthetic_risk_off.csv")).read_text().splitlines()
    short = tmp_path / "short_risk_off.csv"
    short.write_text("\n".join([rows[0]] + rows[-17:]) + "\n")
    result = service.backtest(
        strategy="dual_momentum",
        symbol="SYN",
        data_path=fixture_path("synthetic_daily.csv"),
        risk_off_data_path=str(short),
    )
    assert result["data"]["bars"] == 17
    assert result["risk_off_data"]["bars"] == 17 and result["risk_off_data"]["aligned_bars"] == 17
    assert any("dropped 243 primary" in note for note in result["notes"])
    # 17 bars cannot warm a 126-bar momentum: no signal, all cash, but an honest warning.
    assert result["metrics"]["trade_count"] == 0
    assert any("warm-up" in warning for warning in result["warnings"])


def test_risk_off_no_common_timestamps_is_an_error(build_service, tmp_path):
    service, _, _ = build_service()
    other = tmp_path / "other_dates.csv"
    other.write_text(
        "date,open,high,low,close,volume\n"
        "2020-01-01,10,11,9,10,1\n"
        "2020-01-02,10,11,9,10,1\n"
    )
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.backtest(
            strategy="dual_momentum",
            symbol="SYN",
            data_path=fixture_path("synthetic_daily.csv"),
            risk_off_data_path=str(other),
        )
    assert excinfo.value.reason == "no_data"
    assert "fewer than two timestamps" in str(excinfo.value)


def test_dual_momentum_provider_data_with_risk_off_override(build_service):
    coinbase_rows = json.loads(Path(fixture_path("coinbase_btc_daily.json")).read_text())
    from conftest import _iso_to_ts

    def paged(record):
        params = record["params"]
        start = _iso_to_ts(params["start"][0])
        end = _iso_to_ts(params["end"][0])
        page = [row for row in coinbase_rows if start <= row[0] <= end]
        return json_response(list(reversed(page)))

    service, http, _ = build_service(
        routes=[
            ("GET", "/products/BTC-USD/candles", paged),
            ("GET", "/products/ETH-USD/candles", paged),
        ]
    )
    result = service.backtest(
        symbol="BTC-USD", strategy="dual_momentum", risk_off_symbol="ETH-USD", max_bars=200
    )
    assert result["data"]["bars"] == 200
    assert result["risk_off_data"]["symbol"] == "ETH-USD"
    assert result["risk_off_data"]["aligned_bars"] == 200
    assert result["risk_off_data"]["source"] == "coinbase"
    assert http.count("/products/BTC-USD/candles") >= 1
    assert http.count("/products/ETH-USD/candles") >= 1


# ── settings ──────────────────────────────────────────────────────────────────


def test_settings_drive_defaults(build_service):
    service, _, _ = build_service(
        settings={
            "fees_bps": 0.0,
            "slippage_bps": 0.0,
            "initial_cash": 2500.0,
            "risk_free_rate": 0.0,
        }
    )
    result = service.backtest(strategy="ma_cross", data_path=fixture_path("synthetic_daily.csv"))
    assert result["costs"]["fees_bps"] == 0.0
    assert result["costs"]["slippage_bps"] == 0.0
    assert result["costs"]["initial_cash"] == 2500.0
    assert result["metrics"]["initial_equity"] == 2500.0
    assert result["metrics"]["risk_free_rate"] == 0.0
    assert result["metrics"]["total_fees"] == 0.0


def test_call_overrides_beat_settings(build_service):
    service, _, _ = build_service()
    result = service.backtest(
        strategy="ma_cross",
        data_path=fixture_path("synthetic_daily.csv"),
        fees_bps=25.0,
        slippage_bps=0.0,
        initial_cash=2000.0,
        risk_free_rate=0.01,
    )
    assert result["costs"]["fees_bps"] == 25.0
    assert result["costs"]["slippage_bps"] == 0.0
    assert result["costs"]["initial_cash"] == 2000.0
    assert result["metrics"]["risk_free_rate"] == 0.01
    assert result["metrics"]["total_slippage"] == 0.0
    assert result["metrics"]["total_fees"] > 0


def test_settings_are_clamped_and_fall_back_on_garbage(build_service):
    service, _, _ = build_service(settings={"fees_bps": "not-a-number", "slippage_bps": 999999})
    assert service.fees_bps == 10.0
    assert service.slippage_bps == 1000.0
    service2, _, _ = build_service(settings={"initial_cash": -5, "risk_free_rate": 9.0})
    assert service2.initial_cash == 1.0
    assert service2.risk_free_rate == 1.0


# ── saved strategies through the service ──────────────────────────────────────


def test_save_get_list_delete_roundtrip(build_service):
    service, _, _ = build_service()
    saved = service.save_strategy("my_cross", "entry: {always: true}\n", description="Always long")
    assert saved["saved"] is True and saved["created"] is True
    assert saved["name"] == "my_cross"
    assert saved["description"] == "Always long"
    assert saved["summary"]["warmup_bars"] == 0
    assert saved["yaml"] == "entry: {always: true}\n"

    fetched = service.get_strategy("my_cross")
    assert fetched["found"] is True and fetched["saved"] is True and fetched["source"] == "saved"
    assert fetched["yaml"] == "entry: {always: true}\n"
    assert fetched["created_at"] == fetched["updated_at"] == "2027-01-01T02:30:00Z"

    listed = service.list_strategies()
    assert [item["name"] for item in listed["saved"]] == ["my_cross"]

    # Saved strategies are runnable by name.
    result = service.backtest(
        strategy="my_cross", data_path=fixture_path("synthetic_daily.csv"), fees_bps=0.0, slippage_bps=0.0
    )
    assert result["strategy"]["source"] == "saved" and result["strategy"]["name"] == "my_cross"

    deleted = service.delete_strategy("my_cross")
    assert deleted == {"deleted": True, "name": "my_cross"}
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.get_strategy("my_cross")
    assert excinfo.value.reason == "not_found"
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.delete_strategy("my_cross")
    assert excinfo.value.reason == "not_found"


def test_save_overwrite_semantics(build_service):
    service, _, _ = build_service()
    service.save_strategy("mine", "entry: {always: true}\n")
    updated = service.save_strategy(
        "mine", "entry: {always: true}\n# v2\n", description=None, overwrite=True
    )
    assert updated["created"] is False
    assert updated["yaml"].endswith("# v2\n")
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.save_strategy("mine", "entry: {always: true}\n", overwrite=False)
    assert excinfo.value.reason == "already_exists"


def test_save_name_rules_and_validation(build_service):
    service, _, _ = build_service()
    errors = submodule("errors")
    with pytest.raises(errors.StrategyError) as excinfo:
        service.save_strategy("ma_cross", "entry: {always: true}\n")
    assert "built-in template name" in str(excinfo.value)
    with pytest.raises(errors.StrategyError) as excinfo:
        service.save_strategy("Bad Name!", "entry: {always: true}\n")
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(errors.StrategyError) as excinfo:
        service.save_strategy("", "entry: {always: true}\n")
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(errors.StrategyError) as excinfo:
        service.save_strategy("mine", "entry: {always: true}\nname: other\n")
    assert excinfo.value.reason == "invalid_strategy"
    with pytest.raises(errors.StrategyError) as excinfo:
        service.save_strategy("mine", "version: 9\nentry: {always: true}\n")
    assert excinfo.value.reason == "invalid_strategy"
    with pytest.raises(errors.StrategyError) as excinfo:
        service.save_strategy("mine", "   ")
    assert excinfo.value.reason == "invalid_arguments"
    # Nothing was stored by any of the failed saves.
    assert service.list_strategies()["saved"] == []
    # Uppercase names are normalised, and a matching YAML name is accepted.
    saved = service.save_strategy("My_Strategy", "entry: {always: true}\nname: my_strategy\n")
    assert saved["name"] == "my_strategy"
    assert service.get_strategy("MY_STRATEGY")["name"] == "my_strategy"


def test_get_strategy_falls_back_to_templates(build_service):
    service, _, _ = build_service()
    template = service.get_strategy("ma_cross")
    assert template["found"] is True and template["saved"] is False and template["source"] == "template"
    assert template["created_at"] is None and template["updated_at"] is None
    assert "cross_above" in template["yaml"]
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.get_strategy("nothing_here")
    assert excinfo.value.reason == "not_found"


def test_delete_template_is_refused(build_service):
    service, _, _ = build_service()
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.delete_strategy("buy_hold")
    assert "built-in template" in str(excinfo.value)


def test_saved_strategy_storage_policy_denial(tmp_path):
    from hermes_sdk.testing import FakeServices

    service_mod = submodule("service")
    fakes = FakeServices(profile_home=tmp_path, policy=DenyWritePolicy())
    try:
        service = service_mod.StrategyLabService(fakes.to_services(), clock=lambda: CLOCK)
        with pytest.raises(submodule("errors").StrategyError) as excinfo:
            service.save_strategy("mine", "entry: {always: true}\n")
        assert excinfo.value.reason == "storage_unavailable"
        with pytest.raises(submodule("errors").StrategyError) as excinfo:
            service.delete_strategy("mine")
        assert excinfo.value.reason == "storage_unavailable"
        # Reads are still allowed under a write-only denial.
        listed = service.list_strategies()
        assert listed["saved"] == [] and listed["warnings"] == []
    finally:
        fakes.dispose()

    fakes = FakeServices(profile_home=tmp_path, policy=DenyReadPolicy())
    try:
        service = service_mod.StrategyLabService(fakes.to_services(), clock=lambda: CLOCK)
        listed = service.list_strategies()
        assert listed["saved"] == [] and listed["warnings"]
        assert any("denied" in warning.lower() for warning in listed["warnings"])
    finally:
        fakes.dispose()


def test_backtest_with_denied_csv_read(tmp_path):
    from hermes_sdk.testing import FakeServices

    service_mod = submodule("service")
    fakes = FakeServices(profile_home=tmp_path, policy=DenyReadPolicy())
    try:
        service = service_mod.StrategyLabService(fakes.to_services(), clock=lambda: CLOCK)
        with pytest.raises(submodule("errors").StrategyError) as excinfo:
            service.backtest(strategy="buy_hold", data_path=fixture_path("synthetic_daily.csv"))
        assert excinfo.value.reason == "read_denied"
    finally:
        fakes.dispose()


# ── CLI helper: read_text_file ────────────────────────────────────────────────


def test_read_text_file_policy_and_limits(build_service, tmp_path):
    service, _, _ = build_service()
    path = tmp_path / "strategy.yaml"
    path.write_text("entry: {always: true}\n")
    assert service.read_text_file(str(path)) == "entry: {always: true}\n"
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.read_text_file(str(tmp_path / "missing.yaml"))
    assert excinfo.value.reason == "not_found"
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.read_text_file("")
    assert excinfo.value.reason == "invalid_arguments"
    big = tmp_path / "big.yaml"
    big.write_text("x" * 25000)
    with pytest.raises(submodule("errors").StrategyError) as excinfo:
        service.read_text_file(str(big))
    assert excinfo.value.reason == "invalid_arguments"

    from hermes_sdk.testing import FakeServices

    fakes = FakeServices(profile_home=tmp_path, policy=DenyReadPolicy())
    try:
        denied = submodule("service").StrategyLabService(fakes.to_services(), clock=lambda: CLOCK)
        with pytest.raises(submodule("errors").StrategyError) as excinfo:
            denied.read_text_file(str(path))
        assert excinfo.value.reason == "read_denied"
    finally:
        fakes.dispose()


def test_schema_document_exposed_by_service(build_service):
    service, _, _ = build_service()
    doc = service.schema_document()
    assert doc["version"] == 1
    assert doc["example"].startswith("version: 1")
