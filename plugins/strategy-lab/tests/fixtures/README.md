# Test fixtures

All fixtures are used offline by the test suite; nothing here is fetched at test time.

| File | Kind | Provenance |
| --- | --- | --- |
| `coinbase_btc_daily.json` | real OHLCV | Coinbase Exchange public candles, `GET https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=86400&start=…&end=…` (two 300-day pages), captured live on 2027-01-01 UTC and trimmed to the 420 most recent complete daily bars (2025-11-07 → 2026-12-31, newest first, `[time, low, high, open, close, volume]` as the API returns them). |
| `kraken_xbtusd_daily.json` | real OHLCV | Kraken public OHLC, `GET https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=1440`, captured live on 2027-01-01 UTC and trimmed to the 150 most recent complete daily bars (2026-08-04 → 2026-12-31), keeping the API's `{"error": [], "result": {"XXBTZUSD": [...], "last": …}}` shape. |
| `synthetic_daily.csv` | synthetic | 260 deterministic daily bars (2026-01-01 → 2026-09-17): three up-legs and three corrections with a small wiggle, chosen so the built-in templates produce trades. |
| `synthetic_risk_off.csv` | synthetic | 260-bar defensive series on the same dates (smooth positive drift). |
| `synthetic_twelvedata_aapl.json` | synthetic | 45 bars in Twelve Data `time_series` shape (ascending `values`, string numbers). |
| `synthetic_fmp_aapl.json` | synthetic | 45 bars in FMP `historical-price-eod/full` shape (descending rows, numeric values). |
| `synthetic_alphavantage_aapl.json` | synthetic | 45 bars in Alpha Vantage `TIME_SERIES_DAILY` shape (`Time Series (Daily)` dict, newest first). |

The equity payloads are synthetic because testing those parsers requires provider API keys; their
shapes mirror the live APIs the plugin calls. The crypto fixtures are real market data, trimmed only
in length.
