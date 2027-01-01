# Options Lab for Eva

Option chains, a local Black-Scholes engine and income screens for the Eva finance suite.
Read-only market data plus a pure-stdlib calculator: **no orders, no broker, not investment advice**.

- Plugin name: `options-lab` · Toolset: `options` · CLI: `eva options ...`
- Version 0.1.0 · Akita Labs · MIT · requires Hermes `>=1.1.0`
- Runs on NetBSD, FreeBSD, Linux and anywhere Python 3.11+ runs; stdlib only (`math` for the model, `sqlite3` for storage, `urllib.parse` for URL building — HTTP only through `services.http.request`).

## Tools

| Tool | What it does |
| --- | --- |
| `options_chain` | Chain rows for one symbol: strike, expiry, type, bid/ask/last, volume, open interest, IV (decimal + percent), delta/gamma/theta/vega/rho, `greeks_source`, `in_the_money`, source/delay/as_of labels. Filters: expiry, type, strike range, DTE range, min OI, min volume. Pagination: `limit` (default 50, clamped to `max_rows`), `offset`, `has_more`, `next_offset`. |
| `options_summary` | Underlying price, per-expiry DTE/volume/OI, put/call ratios by volume and OI, totals, max pain per expiry, ATM IV per expiry (nearest strike, call+put average when both exist), Cboe `iv30` when available, and IV rank/percentile from the plugin's own rolling SQLite snapshot history. Explicitly returns `status: "insufficient_history"` until `iv_rank_min_samples` distinct days exist. |
| `options_greeks` | Black-Scholes price, delta, gamma, theta (per day), vega (per 1% vol), rho (per 1% rate), implied-volatility solve, intrinsic/time value, quoted vs fair value. Standalone (spot + strike + expiry/dte + vol and/or price) or listed-contract lookup by symbol/strike/expiry/type. |
| `options_screener` | Covered-call and cash-secured-put candidates from a US equity/ETF chain: annualised static return, return if unchanged, downside protection, breakeven, OTM cushion, collateral/max profit per contract, ranked, with delta target ± tolerance, DTE range, OI/volume liquidity filters and positive-bid requirement. Index and crypto chains are rejected with a clear reason. |
| `options_unusual` | Rows ranked by `volume / max(open_interest, 1)` with `open_interest_zero` flags, min volume and min ratio filters, optional expiry/type filters, estimated premium turnover for US options. |

### CLI

```text
eva options summary SYMBOL [--provider ...] [--expiry YYYY-MM-DD]
eva options chain SYMBOL [--expiry DATE] [--type call|put|both] [--min-strike X] [--max-strike X]
                        [--min-dte N] [--max-dte N] [--min-oi N] [--min-volume N]
                        [--limit N] [--offset N] [--provider ...]
eva options greeks [SYMBOL] --strike N (--expiry YYYY-MM-DD | --dte N) [--type call|put]
                        [--spot P] [--price Q | --vol V] [--rate R] [--dividend-yield Q] [--provider ...]
eva options screener SYMBOL [--strategy covered_call|cash_secured_put] [--expiry DATE]
                        [--min-dte N] [--max-dte N] [--target-delta X] [--delta-tolerance X]
                        [--min-oi N] [--min-volume N] [--limit N] [--provider ...]
eva options unusual SYMBOL [--expiry DATE] [--type call|put|both] [--min-volume N]
                        [--min-ratio X] [--limit N] [--provider ...]
```

Examples:

```text
eva options summary AAPL
eva options summary ^SPX --provider cboe
eva options chain AAPL --expiry 2027-01-15 --type call --min-oi 1000 --limit 20
eva options greeks AAPL --strike 335 --expiry 2027-01-15 --type call
eva options greeks --spot 100 --strike 100 --dte 30 --type put --vol 0.25 --price 3.50
eva options screener AAPL --strategy cash_secured_put --min-dte 7 --max-dte 60
eva options unusual BTC
```

## Data sources and delay labels (verified live on 2026-12-31 UTC)

| Source | Host / endpoint | Key | Label | Notes |
| --- | --- | --- | --- | --- |
| Cboe delayed quotes (US primary) | `https://cdn-api.cboe.com/api/global/delayed_quotes/options/{SYMBOL}.json` | none | `delay: "delayed"`, `delay_minutes: 15` | Live check: `cdn.cboe.com` answered `307` redirecting to `cdn-api.cboe.com`; the `cdn-api` host returns `200` JSON only with a `Referer: https://www.cboe.com/` header (requested by the plugin on every call), otherwise `403`. Symbols: `AAPL`, `SPY`, indices as `_SPX` (input `SPX`, `^SPX` or `_SPX` all work). After the US close the values are the last disseminated quote. An invalid symbol also returns `403 AccessDenied` XML; the plugin reports it as "no chain / may not be optionable, or CDN refused this host". Responses are large for indices (`_SPX` ~14 MB, 31k contracts at build time) — parsing is local and cached. |
| Deribit public API (crypto) | `https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency={CCY}&kind=option` and `.../get_instruments?currency={CCY}&kind=option` | none | `delay: "realtime"`, `delay_minutes: null` | Keyless, realtime best bid/ask, last, mark price, mark IV, open interest, volume. Supported option currencies: **BTC, ETH and USDC**. **EUR is not offered**: live check returned `400 {"error":{"code":-32602,"message":"Invalid params","data":{"reason":"invalid currency"}}}`; the plugin says so in chain notes and rejects `provider="deribit"` for non-crypto symbols. `as_of` comes from the response `usIn` server timestamp. |
| marketdata.app (optional fallback) | `https://api.marketdata.app/v1/options/chain/{SYMBOL}/?expiration=all&token=...` | `EVA_FINANCE_MARKETDATA_API_KEY` | `delay: "eod"` | Only called when the key is configured (or `provider="marketdata"` with the key) and Cboe fails or is explicitly skipped. At build time the endpoint returned `203` with a chain body even without a token, but its `updated` timestamp was the prior session's 21:00 UTC close, so free/no-auth data is EOD; the plugin requires the declared key anyway and labels results `eod` with `as_of` = the response `updated` time. The token travels only as a query parameter and is scrubbed from results and errors. |

If a provider fails and a cached snapshot exists under the data directory, the stale snapshot is served with `stale: true`, `stale_note`, and the original `fetched_at`; otherwise the tool returns a `ToolError` with the provider message and a `reason` (`unavailable`, `not_found`, `parse`, `missing_api_key`, `unauthorized`, `blocked`, …).

### Canonical fields, units and labels

- `source`: `cboe` | `deribit` | `marketdata` | `black_scholes` (standalone greeks). `source_name` is human-readable.
- `delay`: `delayed` (Cboe, 15-minute delayed during market hours) | `realtime` (Deribit) | `eod` (marketdata.app observed free snapshot) | `null` for a standalone Black-Scholes calculation.
- `as_of`: provider timestamp, UTC ISO (`Z`). Cboe `timestamp` is treated as UTC (verified: it matched the fetch clock); Deribit uses `usIn`; marketdata.app uses `updated`; standalone greeks uses the current clock.
- `fetched_at`: when the plugin assembled/fetched the data (UTC ISO). `stale`/`stale_note` flag cached fallback.
- `iv` is an annualised **decimal fraction** (`0.2336` = 23.36%); `iv_percent` = `iv × 100`. Cboe's option `iv` is already decimal; Cboe `iv30` (percent) is converted to decimal in `underlying_iv30`; Deribit `mark_iv` (percent) is divided by 100. `iv: 0` from Cboe means "no usable IV" and becomes `null`. Values above 1000% vol are discarded as bad data.
- Cboe greeks are used as published (`greeks_source: "provider"`): delta/gamma per 1.00 underlying move, theta per calendar day, vega per 1 volatility point, rho per 1 rate point. marketdata.app supplies delta/gamma/theta/vega but no rho, so rho is computed locally (`greeks_source: "mixed"`). Deribit publishes no greeks in these endpoints, so all five are computed from `mark_iv` (`greeks_source: "computed"`).
- Deribit premiums are quoted in `premium_currency` (BTC/ETH/USDC coin), not USD; `underlying_price` is the USD index price (USDC-quoted for USDC options). `open_interest`/`volume` are exactly as reported by Deribit; `contract_size` is carried from `get_instruments` (1.0 at build time). Locally computed crypto greeks use standard spot Black-Scholes with Deribit's 08:00 UTC expiry and per-contract `interest_rate` (usually 0) — they are **indicative** and not Deribit's inverse-contract model greeks.
- `greeks_source`: `provider` | `computed` | `mixed` | `none`.
- Expired contracts (expiry date before the quote's `as_of` date) are excluded from chains and summaries and counted in notes. DTE is calendar days from the quote date.

## Black-Scholes engine (`bs.py`)

European options only, continuous dividend yield `q`, continuously compounded rate `r`:

```text
d1 = (ln(S/K) + (r − q + σ²/2)T) / (σ√T),   d2 = d1 − σ√T
Call = S e^{−qT} N(d1) − K e^{−rT} N(d2)
Put  = K e^{−rT} N(−d2) − S e^{−qT} N(−d1)
```

- `delta` = ∂V/∂S; `gamma` = ∂²V/∂S²; `theta` = annual theta / 365 (per calendar day, negative for long options); `vega` = ∂V/∂σ / 100 (per 1 volatility point); `rho` = ∂V/∂r / 100 (per 1 rate point). Cboe's published greeks use the same conventions.
- `T`: for US expiry dates, 16:00 New York (zoneinfo; 21:00 UTC fallback when tzdata is unavailable) computed from the quote time; for Deribit, 08:00 UTC on the expiry date; for `dte` inputs, `dte/365`.
- Implied volatility: Newton steps with bisection fallback inside `[1e-8, 500%]`, price convergence tolerance `1e-12` relative to the option price and a `1e-12` vol bracket. Prices below the European no-arbitrage lower bound, above the upper bound, zero/negative, expired, or above the 500% cap return `iv: null` with an explicit `reason` (`below_no_arbitrage_bound`, `above_no_arbitrage_bound`, `above_solver_range`, `expired_or_zero_time`, `price_not_positive`, `no_convergence`). No IV is ever fabricated. Deep in-the-money quotes at intrinsic can legitimately fail the discounted lower-bound check; that is reported.
- `options_greeks` fair value basis (`quoted_vs_fair.fair_value_basis`): `user_volatility` when `volatility` is supplied, else `provider_iv` when a listed contract has one, else `solved_iv` (in which case fair value equals the quote by construction — the note says so). `implied_volatility` is always the solve from `market_price`/chain quote; it is null when no price exists or the solve failed.
- Standalone calculations use the `risk_free_rate` setting (default 0.04) and `default_dividend_yield` (default 0.0). Crypto contract lookups default to rate 0 / dividend 0 / Deribit 08:00 UTC expiry unless overridden, matching the chain's computed greeks.

## Screener definitions

US equity/ETF chains only (share-settled, 100-share multiplier assumed). Premium is the **bid** (conservative sell side); mid/ask are included.

- Covered call: `static_return = (bid + strike − spot) / spot` (return if called at the strike); `return_if_unchanged = bid / spot`; `annualized_static_return = static_return × 365 / DTE` (null at 0 DTE); `breakeven = spot − bid`; `downside_protection = bid / spot`; `otm_percent = (strike − spot)/spot × 100`; `collateral_per_contract = spot × 100`; `max_profit_per_contract = (strike − spot + bid) × 100`.
- Cash-secured put: `static_return = bid / strike` (return on cash collateral); `breakeven = strike − bid`; `downside_protection = (spot − breakeven) / spot`; `otm_percent = (spot − strike)/spot × 100`; `collateral_per_contract = strike × 100`; `max_profit_per_contract = bid × 100`.
- Filters: exact `expiry` (overrides DTE range) or `min_dte`/`max_dte` (defaults 14–45), `|delta − target| ≤ delta_tolerance` with signed target +target for calls, −target for puts (default 0.30 ± 0.15), `open_interest ≥ min_open_interest` (100), `volume ≥ min_volume` (10), `bid > 0`, and a usable delta. Ranked by annualised static return desc, then delta closeness. Simple returns before fees, taxes, dividends, early assignment and share-price changes.
- Index options (cash-settled, no shares to cover) and Deribit crypto options (coin-settled) are rejected with `reason: "unsupported"` rather than pretending the strategy applies.

## IV rank and why it says "insufficient_history"

Exchange IV rank is not available from the free Cboe/Deribit endpoints. Options Lab builds its own record: every `options_summary` call with a valid front-expiry ATM IV upserts one SQLite row per `(symbol, source, UTC observation date)` in `iv_history` under `services.data_dir`. IV rank and percentile use the trailing `iv_rank_window_days` (default 365) days:

- `status: "insufficient_history"` with `value: null`, `percentile: null`, `samples`, `min_samples` (default 20) and `needed` until at least 20 distinct daily snapshots exist for that symbol **and source**. The current day's observation always counts, even when storage is denied.
- `status: "ok"` once enough history exists: `value = (current − low)/(high − low) × 100`; `percentile` = share of daily snapshots at or below current; `low`/`high`/`history_start`/`history_end` are included. If all values are equal, rank is reported as 50 with the flat history.
- `status: "unavailable"` when no valid ATM IV exists.
- Histories are never seeded with fake data and are never mixed across sources (Cboe vs marketdata.app vs Deribit). `snapshot.recorded` says whether the write succeeded; policy denial or a read-only directory never fails the summary.

## Configuration (`config_schema`)

| Key | Default | Meaning |
| --- | --- | --- |
| `risk_free_rate` | `0.04` | Continuously compounded annual rate (decimal) for Black-Scholes and computed US chain greeks. |
| `default_dividend_yield` | `0.0` | Continuous dividend yield (decimal) for computed US greeks; per-call override in `options_greeks`. |
| `chain_ttl_seconds` | `120` | Response cache TTL; 0 disables caching and stale fallback. |
| `deribit_instruments_ttl_seconds` | `21600` | Deribit instrument metadata cache TTL (6 h). |
| `max_rows` | `500` | Upper bound on `options_chain` page size (clamped and noted). |
| `iv_rank_window_days` | `365` | Trailing daily-snapshot window for IV rank/percentile. |
| `iv_rank_min_samples` | `20` | Distinct daily snapshots required before reporting IV rank. |

Optional secret: `EVA_FINANCE_MARKETDATA_API_KEY` (declared in `optional_env`, password field). It is read through `services.secrets.get`, used only in the marketdata.app query string, and scrubbed from results and error messages.

## Storage, network and privacy

- All HTTP goes through `services.http.request` (host policy + public-address checks). No urllib/socket calls.
- All files are under `services.data_dir`: one SQLite database `options-lab.sqlite3` with a `cache` table (JSON responses + expiry) and an `iv_history` table. Paths are checked with `services.policy.check_read` / `check_write` before every read/write; read paths do not create a database; a denial, corrupt file or read-only directory is logged once and ignored.
- No telemetry, no subprocesses, no background work, no self-updating. No orders, no brokerage, no account access.

## Limitations and deliberate scope choices

- European Black-Scholes only (no American early-exercise/binomial model, no discrete dividends, no volatility surface/skew fitting, no option historical prices).
- Dividends and rates are settings/arguments, not fetched per symbol; default q = 0 means US equity greeks from provider IV are close to Cboe's own when Cboe omits nothing, but local recomputation for rho on marketdata.app and all Deribit greeks are approximations as documented above.
- Cboe free quotes are 15 minutes delayed and can become unavailable if the Cboe CDN blocks the host; symbol-level `403` is reported honestly and cannot be distinguished from a CDN block.
- marketdata.app is optional and observed to be EOD on the free/no-token path; paid-plan freshness may differ and is labelled conservatively `eod`.
- Deribit EUR options do not exist in the API (verified); BTC, ETH and USDC option currencies are supported. Deribit's inverse-contract greeks are not replicated — computed greeks are standard spot-model values, labelled `computed`.
- Screener and unusual-volume premium turnover assume US 100-share multipliers; index/crypto chains are rejected by the screener; crypto turnover is `null`.
- IV rank depends on accumulated local history and is not an exchange-published metric. Snapshots older than the rolling window remain in SQLite (small table) but are excluded from rank.
- No unusual-options "sweeps", exchange opening/closing trade flags, or news; only volume vs open interest from the chain.

## Development and tests

Tests are 100% offline: real, trimmed Cboe/Deribit/marketdata.app responses plus one documented synthetic edge-case payload live in `tests/fixtures/` (provenance in `tests/fixtures/NOTES.md`). HTTP is served by an in-memory `FakeHttp` wired into `FakeServices(http=...)`; time is frozen at the fixtures' quote date; SQLite lives in the test profile's temporary data directory; the plugin root is loaded by path and excluded from pytest package collection.

```sh
cd /srv/eva-agent
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/options-lab/tests -q

cd /srv
eva plugins manifest /srv/eva-market/plugins/options-lab
eva plugins validate /srv/eva-market/plugins/options-lab --require-sdk
eva plugins manifest /srv/eva-market/plugins/options-lab --check
eva plugins doctor /srv/eva-market/plugins/options-lab
```

## Disclaimer

Options Lab is read-only market data and a local calculator. It places no orders and talks to no broker. Quotes may be delayed, end-of-day, stale or unavailable; computed greeks and IV solves are model outputs with assumptions. Nothing here is investment advice.
