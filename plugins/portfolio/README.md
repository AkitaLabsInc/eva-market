# Portfolio for Eva

A local-first investment portfolio ledger for [Eva](https://github.com/AkitaLabsInc/eva).
Track accounts, transactions, cost-basis lots (FIFO or Canadian ACB), valuation,
unrealized/realized P&L, allocation, income, CSV imports/exports and daily net-worth
snapshots — with all data in one SQLite file inside your Eva profile.

```bash
eva plugins install portfolio --enable        # once published to the catalog
eva portfolio accounts                        # list accounts
eva portfolio summary --json
eva portfolio holdings
eva portfolio snapshot
```

Everything is standard-library Python 3.11+ (tested on Python 3.14 / NetBSD 11.1 and written
to run unchanged on FreeBSD, Adamantium (FreeBSD ABI) and Linux). No subprocesses, no
dependencies, no telemetry.

## Data & privacy

* One SQLite database: `<profile>/plugin-data/portfolio/portfolio.db` (`services.data_dir`).
  It holds accounts, transactions, manual prices, the quote cache, the FX cache and daily
  snapshots. Decimal amounts are stored as exact text — binary floating point never touches
  money.
* Nothing is uploaded. The only outbound requests are optional quote/FX lookups made while
  valuing positions (see below). If a lookup fails or no key is configured, valuation still
  works using your manual price, the last cached quote or the cost basis, and says so.
* **Not investment, tax or accounting advice.** Cost-basis figures follow the method you
  choose and the transactions you enter; verify anything tax-related with a professional.
* CSV import reads only the named file, after `services.policy.check_read(path)` allows it.
  CSV export writes only the named file, after `services.policy.check_write(path)` allows it.

## Accounts — `portfolio_accounts`

Accounts: `id`, `name`, `kind` (`brokerage|retirement|crypto|cash|other`), `currency`, `notes`.

| Action | Fields | Notes |
| --- | --- | --- |
| `list` | `include_closed` | Open accounts by default |
| `add` | `name`, `kind`, `currency?`, `notes?` | `currency` defaults to the base currency setting |
| `rename` | `id` or `name`, `new_name` | Names are unique among open accounts (case-insensitive) |
| `close` | `id` or `name`, `force?` | Refuses while positions or non-zero cash remain unless `force=true`; closed accounts reject new transactions but their existing holdings stay valued |

`eva portfolio accounts [--all] [--json]` lists them.

## Transactions — `portfolio_transactions`

Actions: `list`, `add`, `delete`, `import_csv`, `export_csv`.
Edit a transaction by deleting it and adding the corrected one. Each transaction has a
unique id (`tx_…`), `date` (ISO `YYYY-MM-DD`; ISO datetimes are converted to UTC date),
`type`, optional `symbol`, `asset_class`, `quantity`, `price`, `amount`, `currency`, `fees`,
`note`.

| Type | Effect |
| --- | --- |
| `buy` | Adds a lot: quantity at price; **fees are added to the cost basis**; cash decreases by `quantity × price + fees`. `price` may be omitted when `amount` is given (`price = amount ÷ quantity`). |
| `sell` | Consumes lots (FIFO or ACB); **fees reduce the proceeds**; realized P&L = proceeds − removed basis (in base currency, using trade-date FX for both legs); cash increases by `quantity × price − fees`. Overselling is rejected. |
| `dividend` / `interest` | Income, never a cost-basis reduction. `amount` (or `quantity × price`) is added to cash and counted as income; dividends are reported YTD in the summary. |
| `deposit` / `withdrawal` | Cash in / out of the transaction currency. |
| `fee` | Standalone fee: cash out, reported as an expense. |
| `transfer_in` / `transfer_out` | With `symbol` + `quantity`: moves shares at `price` (default 0) with **no cash movement and no realized gain** (`transfer_in` adds a lot, `transfer_out` removes lots at their basis). Without a symbol: moves cash (`amount`). |
| `split` | `quantity` is the **ratio** of new shares per old share: `2` = 2-for-1, `0.5` = 1-for-2 reverse. Every open lot's quantity is multiplied and its per-share cost divided proportionally; total cost basis is unchanged. |

* `currency` defaults to the account currency. Cash is tracked per account **and** currency,
  so a EUR-denominated trade in a USD account draws from that account's EUR cash balance.
* `fees` apply to `buy`, `sell` and `transfer_in` (basis only); they are ignored on cash
  flows, `split` and `transfer_out` (record a `fee` transaction for costs there).
* `asset_class` is inferred when omitted: crypto pairs (e.g. `BTC-USD`, `ETH-EUR`) become
  `crypto`, other symbols `equity`, cash flows without a symbol `cash`. Set it explicitly
  (e.g. `etf`, `bond`, `real_estate`) to control allocation buckets.
* `list` filters: `account`, `symbol`, `type`, `since`, `until`, `limit` (newest N, default
  500, max 5000), returned oldest-first.

### CSV import (`import_csv`)

`path` is required; `dry_run` **defaults to `true`** and returns the parsed preview without
writing anything. Pass `dry_run=false` to commit. Imports are all-or-nothing: if any row has
a problem the commit is aborted and nothing is written.

The parser skips preamble lines and auto-detects the first header row (within the first 25
non-empty lines) using these common aliases (case/punctuation-insensitive):

| Field | Aliases (examples) |
| --- | --- |
| `date` | date, trade date, transaction date, settled, posted, activity date… |
| `account` | account, account name, portfolio, broker… |
| `type` | type, action, transaction type, activity, side… |
| `symbol` | symbol, ticker, security, instrument, asset, stock… |
| `quantity` | quantity, qty, shares, units… |
| `price` | price, unit price, trade price, price per share… |
| `amount` | amount, total, total amount, value, proceeds, gross/net amount… |
| `fee` | fee, fees, commission, commissions, charges, taxes… |
| `currency` | currency, ccy, cur, currency code… |
| `note` | description, note, notes, memo, narration, details… |
| `asset_class` | asset class, asset type, category, class… |

* `mapping` overrides columns: `{"date": "Trade Date", "fee": "Commission", "note": "Memo"}`.
* Action values map common broker wording: Buy/Bought/Purchase, Sell/Sold/Sale,
  Dividend/Div, Interest, Deposit/Wire In/ACH In, Withdrawal/Wire Out, Fee/Commission,
  Transfer In/Journal In, Transfer Out/Journal Out, Split/Stock Split (ratio in the quantity
  column), plus `transfer_in`/`transfer_out`.
* `account` is used for rows without an account column. `create_accounts` (default `true`)
  creates unknown account names from the CSV as `brokerage` accounts using the row currency
  (or the base currency); set it `false` to require accounts to exist first.
* Numbers may have currency symbols, thousands separators, parentheses for negatives or a
  trailing minus. Dates accept ISO first; slash dates default to US `MM/DD/YYYY` and switch
  to day-first when the first number is > 12; `DD-Mon-YYYY` and `Mon D, YYYY` also work.
  Delimiters `, ; tab |` are sniffed.
* Every row is validated with the same rules as `add` (including oversell checks, with the
  CSV line number reported). `dry_run` returns `ok`, `header_row`, `columns`, `total_rows`,
  `valid_rows`, `errors`, `would_create_accounts` and a `rows` preview.

```json
{
  "action": "import_csv",
  "path": "/home/me/Downloads/broker-2026.csv",
  "dry_run": true
}
```

### CSV export (`export_csv`)

`path` (plus optional `account`, `since`, `until`). Writes a generic UTF-8 CSV with columns
`id,account,date,type,symbol,asset_class,quantity,price,amount,currency,fees,note`, which
`import_csv` reads back. Amounts are written unrounded. `eva portfolio export <path>` is the
CLI equivalent.

## Valuation & cost basis — `portfolio_holdings`

`portfolio_holdings(account?, base_currency?, auto_snapshot?)` values every open position.

* **Cost basis**: `cost_basis_method` = `fifo` (default, US-style lots) or `acb`
  (Canadian adjusted cost base / pooled average cost). FIFO shows each open lot (date,
  quantity, per-share cost, cost basis, base-currency cost, FX rate). ACB shows a single
  `acb-pool` lot per position (earliest date, pooled quantity and cost).
* **Fees**: added to buy basis, subtracted from sell proceeds.
* **Dividends** are income, never a basis reduction.
* **Foreign currency**: each buy/sell/dividend converts to the base currency at the
  **trade-date FX** rate when available (Frankfurter/ECB), otherwise at the **current FX**
  rate with `fx_fallback: true` and a top-level warning. Lots keep their acquisition FX so
  unrealized P&L includes the currency effect. Current market value uses current FX.
* **Per-position fields**: `quantity`, `avg_cost` (position currency), `avg_cost_base`,
  `cost_basis` (base currency) and `cost_basis_local`, `market_price` and
  `market_price_base`, `market_value` (base) and `market_value_local`, `unrealized_pnl`
  and `unrealized_pnl_pct`, `realized_pnl` to date (base) and `realized_pnl_local`,
  `pct_of_portfolio` (share of total value including cash), `priced_by`, `priced_at`,
  `stale`, `stale_reason`, `fx_rate`, `fx_source`, `fx_as_of`, `fx_fallback`, and `lots`.
* **Every valuation response** also carries `base_currency`, `priced_at`, `fx_rates`
  (per-currency rate + source + as_of + fallback), `fx_source`, `fx_fallbacks`, `stale`,
  `stale_positions`, `priced_by_cost`, `warnings`, `totals`, `positions` and `cash`.

### Where prices come from

Precedence per symbol/currency:

1. **Manual price** (`portfolio_price`) — an explicit override; no network request is made.
2. **Provider quote** — crypto first on Coinbase Exchange's keyless public ticker
   (`https://api.exchange.coinbase.com/products/{id}/ticker`, e.g. `BTC-USD`); then the
   keyed providers in order: Finnhub → Twelve Data → FMP → Alpha Vantage (first configured
   key that returns a usable price wins).
3. **SQLite quote cache** — a cached quote younger than `quote_cache_ttl_seconds` is fresh;
   an older cached quote is used only when the provider fails and is flagged `stale`.
4. **Cost basis** — `priced_by: "cost"`, `stale: true`, market value equals cost basis (so
   unrealized P&L is zero) with a warning. Nothing is invented.

`priced_by` is one of `manual`, `coinbase`, `finnhub`, `twelve_data`, `fmp`,
`alpha_vantage` or `cost`; `priced_at` is the provider timestamp or manual `as_of`.

Optional provider keys (declared in `optional_env`, read from the profile `.env`):

| Environment variable | Provider |
| --- | --- |
| `EVA_FINANCE_FINNHUB_API_KEY` | Finnhub |
| `EVA_FINANCE_TWELVE_DATA_API_KEY` | Twelve Data |
| `EVA_FINANCE_FMP_API_KEY` | Financial Modeling Prep |
| `EVA_FINANCE_ALPHA_VANTAGE_API_KEY` | Alpha Vantage |

Free tiers have their own personal-use terms and rate limits; that is between you and the
provider. Keyless FX comes from Frankfurter (ECB reference rates,
`https://api.frankfurter.dev/v1/...`), cached in SQLite (historical rates permanently,
latest rates for the TTL). If FX is unavailable the conversion falls back to rate 1 with an
`unavailable` source and a warning.

### Manual prices — `portfolio_price`

`portfolio_price(symbol, price, as_of?, currency?, clear?)` stores a manual unit price
(`priced_by: "manual"`) for the position currency (default: base currency). Pass `clear=true`
to delete it and resume provider/cost pricing. `as_of` accepts an ISO date or datetime
(default now).

## Summary — `portfolio_summary`

`portfolio_summary(base_currency?)` returns:

* `total_value`, `positions_value`, `cash_value`, `cost_basis`, `unrealized_pnl` +
  `unrealized_pnl_pct`, `realized_pnl` (all time), `dividend_income_ytd`,
  `interest_income_ytd`, `income_ytd`, `fees_total`, `positions_count`
* `accounts` — totals, realized P&L and dividend YTD per account
* `allocation` — by asset class, with cash as its own bucket, percentages of total value
* `by_currency` — positions and cash per currency, converted to base
* `top_symbols` — the 10 largest symbols by market value
* `cash_balances` — every non-zero cash balance per account/currency
* the same valuation header as holdings (`base_currency`, `priced_at`, `fx_rates`,
  `fx_source`, `fx_fallbacks`, `stale`, `warnings…`)

Dividend/interest YTD uses the current UTC year.

## Snapshots & history — `portfolio_history`

* `portfolio_holdings` records **today's** snapshot once per day after a full-portfolio call
  when `auto_snapshot` is on (default). Re-running the same day replaces that day's row.
  Account-filtered holdings never write a snapshot.
* `portfolio_history(limit=90, base_currency?, snapshot?)` lists snapshots oldest-first for
  the most recent `limit` days (1–1000). `snapshot=true` records today first.
* `eva portfolio snapshot` records today's value explicitly.
* Snapshots are per base currency and keep: `date`, `base_currency`, `total_value`,
  `positions_value`, `cash_value`, `cost_basis`, `unrealized_pnl`, `realized_pnl`,
  `dividend_income_ytd`, `positions_count`, `stale`, `priced_by_cost`, `fx_source`,
  `priced_at`, `cost_basis_method`, `created_at`.

## CLI

```bash
eva portfolio summary [--base-currency USD] [--json]
eva portfolio holdings [--account NAME] [--base-currency USD] [--json]
eva portfolio accounts [--all] [--json]
eva portfolio snapshot [--base-currency USD] [--json]
eva portfolio export PATH [--account NAME] [--json]
```

Text output is a readable summary/table; `--json` prints the same structure as the tools.

## Settings (`config_schema`)

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `base_currency` | str | `USD` | Reporting currency |
| `cost_basis_method` | str (`fifo`\|`acb`) | `fifo` | Lots or pooled average cost |
| `quote_cache_ttl_seconds` | int | `900` | Freshness window for quotes (and latest FX); 0 = always refetch, cache only as stale fallback |
| `auto_snapshot` | bool | `true` | Snapshot once per day after full-portfolio holdings |

Set them with `eva config set --force plugins.entries.portfolio.settings.cost_basis_method acb`
or the Desktop plugin settings form.

## Known limitations

* No short positions, options, corporate actions beyond splits, or tax-lot optimisation
  (specific-lot identification); ACB pools per account + symbol + currency.
* Realized P&L is computed on every read by replaying the account's transactions; deleting
  and re-adding a transaction rewrites history (there is no audit log).
* Multi-currency accounts track cash per currency; there is no automatic FX conversion
  between cash balances.
* Manual FX rates are not supported — if Frankfurter is unreachable, foreign amounts are
  shown at rate 1 with an explicit `unavailable` flag (use base-currency accounts or wait
  for connectivity for accurate FX).
* Quote providers are best-effort personal use; symbols must match each provider's format
  (e.g. `MSFT`, `SAP.DE`, `BTC-USD`).
