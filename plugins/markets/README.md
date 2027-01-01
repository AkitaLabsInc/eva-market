# Markets (Eva plugin)

The unified market-data layer for the Eva finance suite: quotes, OHLCV history, symbol
search and daily FX conversion for US equities/ETFs, crypto and FX — with provider fallback
and honest **source / delay** labels (`realtime`, `delayed`, `eod`).

Original MIT code by Akita Labs (no upstream project).

## Install

```bash
eva plugins install markets
```

## What works without a key

- **Crypto quotes & history:** Coinbase Exchange public API (keyless) with Kraken public API
  as fallback — `BTC-USD`, `ETH-USD`, bare `BTC` → `BTC-USD`; intervals 1m/5m/15m/30m/1h/4h/
  6h/1d/1w.
- **FX quotes & conversion:** Frankfurter daily reference rates (keyless; falls back to the
  ECB daily reference XML, and the Bank of Canada Valet API for USD/CAD).
- **Crypto search:** Coinbase products catalogue.

## Equities need your own free key

Set any of these in the profile environment (`eva config set --prompt` or `.env`).
They are declared optional env vars, used in this priority order, and never logged or
echoed:

| Key | Provider | Free tier | Delay label |
|---|---|---|---|
| `EVA_FINANCE_FINNHUB_API_KEY` | Finnhub (`finnhub.io`) | 60 calls/min | `realtime` |
| `EVA_FINANCE_TWELVE_DATA_API_KEY` | Twelve Data (`api.twelvedata.com`) | 8 credits/min | `realtime` (15-min delayed on some plans is reported by the provider's data) |
| `EVA_FINANCE_FMP_API_KEY` | Financial Modeling Prep | 250 requests/day | `eod` |
| `EVA_FINANCE_ALPHA_VANTAGE_API_KEY` | Alpha Vantage | 25 requests/day | `eod` |

Providers are tried in that order; if the first one fails or lacks the symbol, the next is
tried. Without any key, equity requests return a clear error naming the env vars to set —
crypto and FX still work.

## Tools (`markets` toolset)

| Tool | Arguments | Returns |
|---|---|---|
| `market_quote` | `symbols` (one symbol, comma list, or array), `asset_class` (`auto`/`equity`/`crypto`/`fx`/`etf`/`index`; default `auto`) | For each symbol: price, change, % change, day high/low, previous close, currency, `provider`, `delay`, `as_of`, `fetched_at`, `stale` — or an `error` entry per failed symbol |
| `market_history` | `symbol`, `interval` (`1d` default; aliases like `daily`, `1week`, `1month`; crypto also intraday), `lookback_days`, `limit` | Ascending OHLCV bars (`t`, `o`, `h`, `l`, `c`, `v`), provider and delay label |
| `market_search` | `query`, `asset_class` | Matching symbols with name, exchange and asset class (`auto` searches crypto keyless and equities with your key) |
| `market_convert` | `amount`, `from_currency` (default `fiat_base`), `to_currency`, `date` (optional YYYY-MM-DD) | Rate, converted amount, provider, delay, rate date |
| `market_providers` | — | Every provider with `id`, what it covers, `configured` (key set or keyless), `key_env`, and `delay` |

## CLI

```bash
eva markets providers
eva markets quote AAPL,MSFT BTC-USD EUR/USD
eva markets quote --symbol NVDA --asset-class equity
eva markets convert 100 USD EUR
```

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `default_asset_class` | `auto` | Asset class applied to plain tickers when a request says `auto` (`auto`, `equity`, `crypto`, `fx`, `etf`, `index`). Obvious crypto/FX pairs are still detected. |
| `cache_ttl_seconds` | 20 | Seconds a quote stays cached (0 disables caching). History/FX use 6 h, search 24 h. |
| `fiat_base` | `USD` | Default source currency for `market_convert` and the assumed quote currency for a bare crypto symbol. |

Quotes are cached in a local SQLite file under the plugin data directory. If the refresh
fails and a cached quote exists, the last good value is returned marked `stale: true`.

## Data sources & disclosure

- **Hosts contacted:** `api.exchange.coinbase.com`, `api.kraken.com` (crypto);
  `api.frankfurter.dev` / `api.frankfurter.app`, `www.ecb.europa.eu`, `www.bankofcanada.ca`
  (FX); and whichever equity providers you configure (`finnhub.io`, `api.twelvedata.com`,
  `financialmodelingprep.com`, `www.alphavantage.co`).
- **What is sent:** only the symbols/pairs/queries you ask for — no account identifiers.
  Keys stay in Eva secrets and never appear in results or error text.
- **Files:** one SQLite cache under `services.data_dir`; nothing else is written.
- **No subprocesses, no telemetry, no background work.**
- Free tiers are personal-use; data may be delayed, end-of-day, unadjusted or limited in
  range. Each row says which provider answered and whether data is realtime/delayed/EOD.
  **Nothing here is investment advice.**

## Tests

Offline suite (44 tests, stubbed transport):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/markets/tests -q
```

## Platform notes

Pure Python stdlib (plus the Eva SDK). Works on NetBSD, FreeBSD, Linux and Adamantium.
