# Test fixture provenance

All files except `synthetic_edge_cboe.json` are **trimmed real responses** fetched from this
host on 2026-12-31 between 21:52 and 21:54 UTC (before the host rebooted). Trimming only
removed rows and kept whole JSON objects/columns; no prices, Greeks, IVs, timestamps or
counts were edited. Tests are 100% offline and never touch the network.

| File | Source URL | Live result | How it was trimmed |
| --- | --- | --- | --- |
| `cboe_aapl_20261231.json` | `https://cdn-api.cboe.com/api/global/delayed_quotes/options/AAPL.json` (reached via `307` from `cdn.cboe.com`; request sent `Referer: https://www.cboe.com/`) | HTTP 200, 1,561,968 bytes, top-level `timestamp` `2026-12-31 21:52:45`, 3,500 options, `current_price` 336.63 | 134 real option objects kept: expiry 261231 strikes 330–345; 270115 strikes 300–370; 270122 strikes 325–350; 270219 strikes 310–360; 270521 strikes 300–380. Top-level `timestamp`, `symbol` and all `data` metadata preserved. |
| `cboe_spx_20261231.json` | `https://cdn-api.cboe.com/api/global/delayed_quotes/options/_SPX.json` | HTTP 200, 13,999,838 bytes, `timestamp` `2026-12-31 21:52:34`, 31,490 options, `current_price` 7265.6099, `security_type` `index` | 70 real rows near 7265 across expiry 270113 (`SPXW`) and 270115 (both `SPX` and `SPXW` roots). All metadata preserved. |
| `cboe_error_403.xml` | `https://cdn-api.cboe.com/api/global/delayed_quotes/options/ZZZZINVALID.json` with the Referer header | HTTP 403, 111-byte S3 `AccessDenied` XML | Whole body kept. |
| `deribit_book_btc_20261231.json` | `https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=option` | HTTP 200, 530,924 bytes, 978 option rows | 72 real rows kept: all 36 rows for `15JAN27`, plus the 12 strikes nearest the money for each of `8JAN27`, `29JAN27`, `25JUN27`. JSON-RPC wrapper (`usIn`/`usOut`/`usDiff`/`testnet`) preserved. |
| `deribit_instruments_btc_20261231.json` | `https://www.deribit.com/api/v2/public/get_instruments?currency=BTC&kind=option` | HTTP 200, 854,049 bytes, 978 instruments | Only the 72 instruments matching the kept book rows; all instrument fields preserved (`contract_size` 1.0, `expiration_timestamp`, `strike`, `option_type`, ...). |
| `deribit_error_invalid_currency.json` | `https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=EUR&kind=option` | HTTP 400, detail `Invalid params` / data.reason `invalid currency`, code -32602 | Whole JSON body kept (only whitespace removed). This is why the plugin documents that Deribit offers BTC/ETH/USDC option currencies but not EUR. |
| `marketdata_aapl_chain_20261231.json` | `https://api.marketdata.app/v1/options/chain/AAPL/?expiration=all` (no token) | HTTP 203, 579,607 bytes, 3,546 rows, 25 top-level keys (24 column arrays + `s`), `updated` epoch 1798664400 (2026-12-30T21:00:00Z) | 44 real rows kept: expiry 1800046800 (2027-01-15) strikes 320–355 and expiry 1799096400 (2027-01-04) strikes 330–345. All 24 column arrays kept with matching indices (`s: "ok"`). Note: the plugin still requires `EVA_FINANCE_MARKETDATA_API_KEY` before calling marketdata.app; the endpoint answered without one at build time and is labelled `eod` because `updated` was the prior session. |
| `synthetic_edge_cboe.json` | **SYNTHETIC** (hand-built CBOE-shaped payload, not a real response) | n/a | Edge cases for parser/service tests: normal call/put, Cboe `iv: 0.0`, zero bid/ask, zero open interest with volume 500, a row of nulls, a malformed OCC symbol (skipped and counted), and an expired 2020-12-31 contract (excluded from chain/summary, counted in notes). |

Other live checks performed (not saved as fixtures):

- `cdn.cboe.com` returns `307` to `cdn-api.cboe.com`; `cdn-api.cboe.com` returns `403`
  without `Referer: https://www.cboe.com/` and `200` with it.
- `GET /public/get_index_price?index_name=btc_usd` returned HTTP 200 (163 bytes); the
  chain parser uses the per-row `underlying_price` from the book summary instead.
- `currency=ETH` book summary returned HTTP 200 (399,825 bytes); `currency=USDC` returned
  HTTP 200 (1,697,144 bytes, `ETH_USDC-...` instruments); `currency=USDT` returned HTTP 200
  with an empty result list.
- `https://api.marketdata.app/v1/options/expirations/AAPL/` returned HTTP 203 (372 bytes);
  `.../chain/AAPL/?expiration=2027-01-22` returned HTTP 203 (16,818 bytes); the default
  chain without `expiration` returned only the nearest expiry (218 rows), so the plugin
  requests `?expiration=all`.
