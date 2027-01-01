"""Tests for OHLCV loading: Coinbase/Kraken crypto, BYO-key equities and CSV (data.py)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from conftest import (
    CLOCK,
    KEY_ALPHA,
    KEY_FMP,
    KEY_TWELVE,
    DenyReadPolicy,
    FakeHttp,
    coinbase_paged_route,
    equity_route,
    fixture_json,
    fixture_path,
    json_response,
    kraken_route,
    submodule,
)

DAY = 86400


@pytest.fixture(scope="module")
def data():
    return submodule("data")


class Secrets:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, name):
        return self.values.get(name)


def ts(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


def iso(value: int) -> str:
    return submodule("models").utc_iso(value)


# ── symbol helpers ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "symbol, asset_class, expected",
    [
        ("BTC-USD", "auto", "crypto"),
        ("btc/usd", "auto", "crypto"),
        ("BTC_USD", "auto", "crypto"),
        ("BTC", "auto", "crypto"),
        ("ETH", "auto", "crypto"),
        ("AAPL", "auto", "equity"),
        ("SPY", "auto", "equity"),
        ("AGG", "auto", "equity"),
        ("AAPL", "crypto", "crypto"),
        ("BTC-USD", "equity", "equity"),
    ],
)
def test_classify_symbol(data, symbol, asset_class, expected):
    assert data.classify_symbol(symbol, asset_class) == expected


def test_crypto_pair_and_kraken_pair_names(data):
    assert data.crypto_pair("BTC") == "BTC-USD"
    assert data.crypto_pair("btc/usd") == "BTC-USD"
    assert data.crypto_pair("ETH-USD") == "ETH-USD"
    assert data.kraken_pair_name("BTC-USD") == "XBTUSD"
    assert data.kraken_pair_name("DOGE-USD") == "XDGUSD"
    assert data.kraken_pair_name("ETH-USD") == "ETHUSD"


# ── Coinbase ───────────────────────────────────────────────────────────────────


def test_coinbase_basic_maps_candle_fields(data):
    http = FakeHttp([coinbase_paged_route()])
    bars, warnings = data.fetch_coinbase_candles(
        http, "BTC-USD", "1d", max_bars=150, now=CLOCK, interval_ms=0
    )
    assert len(bars) == 150
    assert len(http.requests) == 1
    assert "granularity=86400" in http.requests[0]["url"]
    rows = fixture_json("coinbase_btc_daily.json")
    by_time = {row[0]: row for row in rows}
    first = bars[0]
    source = by_time[first.t]
    # Coinbase row order: [time, low, high, open, close, volume]
    assert first.low == pytest.approx(source[1])
    assert first.high == pytest.approx(source[2])
    assert first.open == pytest.approx(source[3])
    assert first.close == pytest.approx(source[4])
    assert first.volume == pytest.approx(source[5])
    assert [bar.t for bar in bars] == sorted(bar.t for bar in bars)
    assert iso(bars[0].t) == "2026-08-04"
    assert iso(bars[-1].t) == "2026-12-31"
    assert any("300 candles per request" in warning for warning in warnings)


def test_coinbase_paginates_beyond_300_bars(data):
    http = FakeHttp([coinbase_paged_route()])
    bars, _ = data.fetch_coinbase_candles(
        http, "BTC-USD", "1d", max_bars=420, now=CLOCK, interval_ms=0
    )
    assert len(bars) == 420
    assert len(http.requests) == 2
    assert [bar.t for bar in bars] == sorted({bar.t for bar in bars})
    assert iso(bars[0].t) == "2025-11-07"
    assert iso(bars[-1].t) == "2026-12-31"
    # The second request ends one day before the first request's oldest candle.
    first_start = ts(http.requests[0]["params"]["start"][0])
    second_end = ts(http.requests[1]["params"]["end"][0])
    assert second_end == first_start - DAY


def test_coinbase_drops_unfinished_last_candle(data):
    http = FakeHttp([coinbase_paged_route()])
    bars, warnings = data.fetch_coinbase_candles(
        http, "BTC-USD", "1d", max_bars=150, now=ts("2026-12-31T12:00:00"), interval_ms=0
    )
    assert iso(bars[-1].t) == "2026-12-30"
    assert len(bars) == 150
    assert any("Dropped" in warning and "unfinished" in warning for warning in warnings)


def test_coinbase_error_payload_and_http_failure(data):
    http = FakeHttp([("GET", "/candles", json_response({"message": "NotFound"}, 404))])
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_coinbase_candles(http, "NOPE-USD", "1d", max_bars=100, now=CLOCK)
    assert "coinbase: HTTP 404" in str(excinfo.value)

    class FailingHttp(FakeHttp):
        def request(self, *args, **kwargs):
            return json_response({"message": "boom"}, 500)

    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_coinbase_candles(FailingHttp([]), "BTC-USD", "1d", max_bars=100, now=CLOCK)
    assert "HTTP 500" in str(excinfo.value)
    assert "https://" not in str(excinfo.value)


def test_coinbase_rejects_unsupported_interval(data):
    http = FakeHttp([])
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_coinbase_candles(http, "BTC-USD", "4h", max_bars=100, now=CLOCK)
    assert excinfo.value.reason == "invalid_arguments"
    assert "not supported" in str(excinfo.value)


# ── Kraken ─────────────────────────────────────────────────────────────────────


def test_kraken_basic_maps_ohlc_fields(data):
    http = FakeHttp([kraken_route()])
    bars, warnings = data.fetch_kraken_ohlc(
        http, "BTC-USD", "1d", max_bars=150, now=CLOCK, interval_ms=0
    )
    assert len(bars) == 150
    assert "pair=XBTUSD" in http.requests[0]["url"]
    assert "interval=1440" in http.requests[0]["url"]
    rows = fixture_json("kraken_xbtusd_daily.json")["result"]["XXBTZUSD"]
    source = rows[0]
    first = bars[0]
    assert first.t == source[0]
    assert first.open == pytest.approx(float(source[1]))
    assert first.high == pytest.approx(float(source[2]))
    assert first.low == pytest.approx(float(source[3]))
    assert first.close == pytest.approx(float(source[4]))
    assert first.volume == pytest.approx(float(source[6]))
    assert iso(bars[0].t) == "2026-08-04"
    assert iso(bars[-1].t) == "2026-12-31"
    assert any("Kraken public OHLC" in warning for warning in warnings)


def test_kraken_error_list_is_reported(data):
    http = FakeHttp([("GET", "/0/public/OHLC", json_response({"error": ["EQuery:Unknown asset pair"]}))])
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_kraken_ohlc(http, "NOPE-USD", "1d", max_bars=100, now=CLOCK)
    assert "EQuery:Unknown asset pair" in str(excinfo.value)
    assert excinfo.value.reason == "data_unavailable"


def test_kraken_paginates_with_since(data):
    base = ts("2024-01-01")
    rows = []
    for index in range(1000):
        stamp = base + index * DAY
        price = 100 + index * 0.01
        rows.append([stamp, str(price), str(price + 1), str(price - 1), str(price), str(price), "10.5", 5])

    def responder(record):
        since = int(record["params"].get("since", ["0"])[0]) if "since" in record["params"] else None
        if since is None:
            return json_response({"error": [], "result": {"XXBTZUSD": rows[-720:], "last": rows[-1][0]}})
        page = [row for row in rows if row[0] >= since][:720]
        return json_response({"error": [], "result": {"XXBTZUSD": page, "last": rows[-1][0]}})

    http = FakeHttp([("GET", "/0/public/OHLC", responder)])
    now = rows[-1][0] + 2 * DAY
    bars, _ = data.fetch_kraken_ohlc(http, "BTC-USD", "1d", max_bars=900, now=now, interval_ms=0)
    assert len(bars) == 900
    assert len(http.requests) == 2
    assert "since" in http.requests[0]["params"]
    assert [bar.t for bar in bars] == sorted({bar.t for bar in bars})
    assert bars[-1].t == rows[-1][0]


def test_kraken_drops_unfinished_bar(data):
    http = FakeHttp([kraken_route()])
    bars, warnings = data.fetch_kraken_ohlc(
        http, "BTC-USD", "1d", max_bars=150, now=ts("2026-12-31T06:00:00"), interval_ms=0
    )
    assert iso(bars[-1].t) == "2026-12-30"
    assert any("Dropped" in warning for warning in warnings)


# ── crypto chain ───────────────────────────────────────────────────────────────


def test_crypto_history_coinbase_first(data):
    http = FakeHttp([coinbase_paged_route(), kraken_route()])
    bars, provider, warnings = data.fetch_crypto_history(http, "BTC-USD", "1d", max_bars=100, now=CLOCK)
    assert provider == "coinbase"
    assert len(bars) == 100
    assert http.count("/products/BTC-USD/candles") == 1
    assert http.count("/0/public/OHLC") == 0


def test_crypto_history_falls_back_to_kraken(data):
    http = FakeHttp(
        [
            ("GET", "/products/BTC-USD/candles", json_response({"message": "rate limited"}, 429)),
            kraken_route(),
        ]
    )
    bars, provider, _ = data.fetch_crypto_history(http, "BTC", "1d", max_bars=100, now=CLOCK)
    assert provider == "kraken"
    assert len(bars) == 100
    assert http.count("/candles") == 1 and http.count("/OHLC") == 1


def test_crypto_history_all_fail(data):
    http = FakeHttp(
        [
            ("GET", "/candles", json_response({"message": "down"}, 503)),
            ("GET", "/OHLC", json_response({"error": ["EGeneral:Temporary error"]})),
        ]
    )
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_crypto_history(http, "BTC-USD", "1d", max_bars=100, now=CLOCK)
    text = str(excinfo.value)
    assert "All crypto history sources failed for BTC-USD" in text
    assert "coinbase" in text and "kraken" in text
    assert excinfo.value.reason == "data_unavailable"


def test_crypto_history_interval_validation(data):
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_crypto_history(FakeHttp([]), "BTC-USD", "5m", max_bars=100, now=CLOCK)
    assert excinfo.value.reason == "invalid_arguments"
    assert "1h" in str(excinfo.value)


# ── equities (BYO key) ─────────────────────────────────────────────────────────


def test_equity_without_key_explains_the_three_env_names(data):
    http = FakeHttp([])
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_equity_history(http, Secrets(), "AAPL", "1d", max_bars=60, now=CLOCK)
    text = str(excinfo.value)
    assert excinfo.value.reason == "data_unavailable"
    assert KEY_TWELVE in text and KEY_FMP in text and KEY_ALPHA in text
    assert "data_path" in text
    assert http.requests == []


def test_equity_twelvedata_parses_and_sends_key(data):
    http = FakeHttp([equity_route("twelvedata", None)])
    bars, provider, warnings = data.fetch_equity_history(
        http, Secrets({KEY_TWELVE: "td-key"}), "aapl", "1d", max_bars=60, now=CLOCK
    )
    assert provider == "twelvedata"
    assert len(bars) == 45
    assert iso(bars[0].t) == "2026-01-01"
    assert iso(bars[-1].t) == "2026-02-14"
    request = http.requests[0]
    assert request["params"]["symbol"] == ["AAPL"]
    assert request["params"]["apikey"] == ["td-key"]
    assert request["params"]["interval"] == ["1day"]
    assert request["params"]["order"] == ["ASC"]
    rows = fixture_json("synthetic_twelvedata_aapl.json")["values"]
    assert bars[0].open == pytest.approx(float(rows[0]["open"]))
    assert bars[-1].close == pytest.approx(float(rows[-1]["close"]))
    assert any("Twelve Data" in warning for warning in warnings)


def test_equity_falls_back_to_fmp_when_twelvedata_fails(data):
    http = FakeHttp(
        [
            ("GET", "/time_series", json_response({"status": "error", "message": "You have run out of API credits"})),
            equity_route("fmp", None),
        ]
    )
    bars, provider, warnings = data.fetch_equity_history(
        http,
        Secrets({KEY_TWELVE: "td-key", KEY_FMP: "fmp-key"}),
        "AAPL",
        "1d",
        max_bars=60,
        now=CLOCK,
    )
    assert provider == "fmp"
    assert len(bars) == 45
    # FMP fixture is newest-first; the loader must sort ascending.
    assert [bar.t for bar in bars] == sorted(bar.t for bar in bars)
    assert iso(bars[0].t) == "2026-01-01"
    assert any("FMP" in warning for warning in warnings)


def test_equity_falls_back_to_alphavantage(data):
    http = FakeHttp(
        [
            ("GET", "/time_series", json_response({"status": "error", "message": "credits"})),
            ("GET", "/stable/historical-price-eod/full", json_response({"Error Message": "limit"}, 500)),
            equity_route("alphavantage", None),
        ]
    )
    bars, provider, warnings = data.fetch_equity_history(
        http,
        Secrets({KEY_TWELVE: "td", KEY_FMP: "fmp", KEY_ALPHA: "av"}),
        "AAPL",
        "1d",
        max_bars=60,
        now=CLOCK,
    )
    assert provider == "alphavantage"
    assert len(bars) == 45
    assert iso(bars[0].t) == "2026-01-01"
    assert any("Alpha Vantage" in warning for warning in warnings)


def test_equity_errors_scrub_the_api_key(data):
    secret = "sk-super-secret-12345"
    http = FakeHttp(
        [
            ("GET", "/time_series", json_response({"status": "error", "message": f"Invalid API key {secret}"})),
            ("GET", "/stable/historical-price-eod/full", json_response({"message": f"bad key {secret}"}, 401)),
        ]
    )
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_equity_history(
            http,
            Secrets({KEY_TWELVE: secret, KEY_FMP: secret}),
            "AAPL",
            "1d",
            max_bars=60,
            now=CLOCK,
        )
    text = str(excinfo.value)
    assert secret not in text
    assert "[REDACTED]" in text
    assert "All configured equity history providers failed" in text


def test_equity_rejects_intraday_interval(data):
    with pytest.raises(data.StrategyError) as excinfo:
        data.fetch_equity_history(
            FakeHttp([]), Secrets({KEY_TWELVE: "k"}), "AAPL", "1h", max_bars=60, now=CLOCK
        )
    assert excinfo.value.reason == "invalid_arguments"
    assert "1d, 1w" in str(excinfo.value)


def test_equity_weekly_resamples_daily(data):
    http = FakeHttp([equity_route("twelvedata", None)])
    bars, provider, warnings = data.fetch_equity_history(
        http, Secrets({KEY_TWELVE: "td-key"}), "AAPL", "1w", max_bars=60, now=CLOCK
    )
    assert provider == "twelvedata"
    assert 5 <= len(bars) <= 8
    assert any("Weekly bars aggregated locally" in warning for warning in warnings)
    for bar in bars:
        assert datetime.fromtimestamp(bar.t, timezone.utc).weekday() == 0
        assert bar.high >= bar.low and bar.volume >= 0
    assert [bar.t for bar in bars] == sorted(bar.t for bar in bars)


def test_resample_weekly_aggregation(data):
    from conftest import submodule

    models = submodule("models")
    # 2026-01-01 is a Thursday; 2026-01-05 is a Monday.
    days = ["2026-01-01", "2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07"]
    closes = [10.0, 11.0, 20.0, 18.0, 22.0]
    bars = [
        models.Bar(ts(day), close - 1, close + 2, close - 2, close, 100.0)
        for day, close in zip(days, closes)
    ]
    weekly = data.resample_weekly(bars)
    assert len(weekly) == 2
    first, second = weekly
    assert iso(first.t) == "2025-12-29"  # Monday of the ISO week holding Jan 1-2
    assert first.open == pytest.approx(9.0) and first.close == pytest.approx(11.0)
    assert first.high == pytest.approx(13.0) and first.low == pytest.approx(8.0)
    assert first.volume == pytest.approx(200.0)
    assert iso(second.t) == "2026-01-05"
    assert second.open == pytest.approx(19.0) and second.close == pytest.approx(22.0)
    assert second.volume == pytest.approx(300.0)


# ── CSV ────────────────────────────────────────────────────────────────────────


def test_csv_loads_synthetic_fixture(data):
    loaded = data.load_csv(fixture_path("synthetic_daily.csv"), SimpleNamespace(policy=None))
    assert loaded.source == "csv"
    assert loaded.delay == "n/a"
    assert loaded.symbol == "synthetic_daily"
    assert len(loaded.bars) == 260
    assert iso(loaded.bars[0].t) == "2026-01-01"
    assert iso(loaded.bars[-1].t) == "2026-09-17"
    assert loaded.bars[0].open == pytest.approx(100.0)
    assert loaded.bars[0].close == pytest.approx(100.79)
    assert any("User-supplied CSV" in warning for warning in loaded.warnings)
    assert loaded.fetched_at is None
    assert loaded.cached is False and loaded.stale is False


def test_csv_accepts_label_and_max_bars(data):
    loaded = data.load_csv(
        fixture_path("synthetic_daily.csv"),
        SimpleNamespace(policy=None),
        symbol="SYN",
        max_bars=50,
    )
    assert len(loaded.bars) == 50
    assert iso(loaded.bars[-1].t) == "2026-09-17"


def test_csv_variants_sort_dedupe_and_volume_default(data, tmp_path):
    content = (
        "Date,Open,High,Low,Close\n"
        "2026-01-03T00:00:00Z,12,13,11,12.5\n"
        "2026-01-01,10,11,9,10.5\n"
        "2026-01-01,10,11,9,10.75\n"
        "20260104,14,15,13,14.5\n"
    )
    path = tmp_path / "variants.csv"
    path.write_text(content)
    loaded = data.load_csv(path, SimpleNamespace(policy=None))
    assert [iso(bar.t) for bar in loaded.bars] == ["2026-01-01", "2026-01-03", "2026-01-04"]
    assert loaded.bars[0].close == pytest.approx(10.75)  # last duplicate wins
    assert all(bar.volume == 0.0 for bar in loaded.bars)
    assert any("duplicate timestamp" in warning for warning in loaded.warnings)
    assert any("no volume column" in warning for warning in loaded.warnings)


def test_csv_epoch_timestamps_and_unix_ms(data, tmp_path):
    content = (
        "timestamp,open,high,low,close,volume\n"
        "1767225600,10,11,9,10.5,100\n"
        "1767312000000,10.5,11.5,10,11,200\n"
    )
    path = tmp_path / "epoch.csv"
    path.write_text(content)
    loaded = data.load_csv(path, SimpleNamespace(policy=None))
    assert iso(loaded.bars[0].t) == "2026-01-01"
    assert iso(loaded.bars[1].t) == "2026-01-02"


def test_csv_missing_file(data):
    with pytest.raises(data.StrategyError) as excinfo:
        data.load_csv("/nonexistent/dir/missing.csv", SimpleNamespace(policy=None))
    assert excinfo.value.reason == "no_data"
    assert "not found" in str(excinfo.value).lower()


def test_csv_policy_denied(data):
    services = SimpleNamespace(policy=DenyReadPolicy())
    with pytest.raises(data.StrategyError) as excinfo:
        data.load_csv(fixture_path("synthetic_daily.csv"), services)
    assert excinfo.value.reason == "read_denied"
    assert "denied" in str(excinfo.value).lower()


@pytest.mark.parametrize(
    "content, fragment",
    [
        ("date,open,high,low,close,volume\n2026-01-01,10,11,9,10,1\n", "at least two data rows"),
        ("when,open,high,low,close\n2026-01-01,10,11,9,10\n2026-01-02,10,11,9,10\n", "date column"),
        ("date,open,high,close\n2026-01-01,10,11,10\n2026-01-02,10,11,10\n", "missing required column"),
        ("date,open,high,low,close\nnot-a-date,10,11,9,10\n2026-01-02,10,11,9,10\n", "could not parse date/time"),
        ("date,open,high,low,close\n2026-01-01,10,11,9,10\n2026-01-02,-10,11,9,10\n", "must be positive"),
        ("date,open,high,low,close\n2026-01-01,10,11,12,10\n2026-01-02,10,11,9,10\n", "high >= low"),
        ("date,open,high,low,close,volume\n2026-01-01,10,11,9,10,-5\n2026-01-02,10,11,9,10,1\n", "non-negative"),
        (
            "date,open,high,low,close\n2026-01-01,10,11,9,10\n2026-01-02,ten,11,9,10\n",
            "must be positive",
        ),
    ],
)
def test_csv_validation_errors(data, tmp_path, content, fragment):
    path = tmp_path / "bad.csv"
    path.write_text(content)
    with pytest.raises(data.StrategyError) as excinfo:
        data.load_csv(path, SimpleNamespace(policy=None))
    assert excinfo.value.reason == "invalid_arguments"
    assert fragment.lower() in str(excinfo.value).lower()


def test_csv_error_reports_line_number(data, tmp_path):
    content = (
        "date,open,high,low,close,volume\n"
        "2026-01-01,10,11,9,10,1\n"
        "2026-01-02,10,11,9,10,1\n"
        "bad-date,10,11,9,10,1\n"
    )
    path = tmp_path / "badline.csv"
    path.write_text(content)
    with pytest.raises(data.StrategyError) as excinfo:
        data.load_csv(path, SimpleNamespace(policy=None))
    assert "line 4" in str(excinfo.value)


def test_parse_timestamp_helpers(data):
    models = submodule("models")
    assert models.parse_timestamp("2026-01-01") == ts("2026-01-01")
    assert models.parse_timestamp("2026-01-01T12:30:00Z") == ts("2026-01-01T12:30:00")
    assert models.parse_timestamp("2026-01-01 12:30:00") == ts("2026-01-01T12:30:00")
    assert models.parse_timestamp("20260102") == ts("2026-01-02")
    assert models.parse_timestamp("1767225600") == ts("2026-01-01")
    assert models.parse_timestamp("1767225600000") == ts("2026-01-01")
    assert models.parse_timestamp("") is None
    assert models.parse_timestamp("garbage") is None
    assert models.parse_timestamp("123") is None
    assert models.utc_iso(ts("2026-01-01")) == "2026-01-01"
    assert models.utc_iso(ts("2026-01-01T05:00:00")) == "2026-01-01T05:00:00Z"
