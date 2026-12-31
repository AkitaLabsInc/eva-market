# Macro Data

Keyless US Treasury yield-curve data plus optional-key FRED macro series and a
recession-watch dashboard for Eva. Stdlib only; NetBSD, FreeBSD and Linux.

- **Tools** (toolset `macro`): `macro_yield_curve`, `macro_series`, `macro_series_search`,
  `macro_dashboard`
- **CLI**: `eva macro yield-curve [--date YYYY-MM-DD]`, `eva macro dashboard`,
  `eva macro series SERIES [--start --end --frequency --aggregation --limit]`
- **Network**: `home.treasury.gov` (keyless) and `api.stlouisfed.org` (FRED, optional free
  key `EVA_FINANCE_FRED_API_KEY`), only through `services.http.request`
- **Storage**: one SQLite cache file, `macro-cache.sqlite3`, under `services.data_dir`
- **No subprocesses, no telemetry, no background work.** Not investment advice.

## Quick start

```bash
eva macro yield-curve                       # latest Treasury curve, spreads, inversion flag
eva macro yield-curve --date 2026-12-30     # curve published on (or before) that day
eva macro dashboard                         # yield spreads + labour/inflation snapshot
eva macro series unemployment --limit 24    # needs EVA_FINANCE_FRED_API_KEY
eva macro series cpi --start 2025-01-01 --frequency quarterly
```

Add the free FRED key to the profile's `.env` (or let Eva's secret prompt do it):

```bash
eva config set --force plugins.entries.macro-data.settings.cache_ttl_seconds 900
# .env: EVA_FINANCE_FRED_API_KEY=<32-hex key from https://fred.stlouisfed.org/docs/api/api_key.html>
```

Without the key, `macro_yield_curve` and the yield-curve part of `macro_dashboard` work
normally; `macro_series`, `macro_series_search` and the FRED dashboard sections return a
clear "not configured" message naming `EVA_FINANCE_FRED_API_KEY` (never fabricated data).

## Tools

All tools are SDK `ToolParams` handlers in toolset `macro`. Success returns a
JSON-serialisable dict; expected failures return a `ToolError` with a `reason`
(`invalid_arguments`, `missing_api_key`, `invalid_api_key`, `unknown_series`,
`rate_limited`, `blocked`, `parse`, `unavailable`, `no_data`, `not_found`).

### `macro_yield_curve(date?)`

US Treasury **Daily Treasury Par Yield Curve Rates**, keyless.

- `date` — optional ISO `YYYY-MM-DD`, not in the future, on or after 1990-01-01. Omit it
  (or pass `latest`) for the newest published curve.
- Result: `{status, as_of, requested_date, exact_match, source: "us_treasury",
  source_name, delay: "eod", units: "percent", maturities, spreads, inversion_flag,
  fetched_at, notes}`.
- `maturities` always carries the standard keys `1m, 1.5m, 2m, 3m, 4m, 6m, 1y, 2y, 3y,
  5y, 7y, 10y, 20y, 30y` (null where Treasury did not publish one) in percent.
- `spreads` has `10y_2y` and `10y_3m`, each `{value, inverted}`, in percentage points
  (long minus short). `inversion_flag` is true when either spread is negative.
- `as_of` is the observation date of the curve actually returned; `requested_date` is
  what you asked for; `exact_match` is false when a weekend/holiday had no published
  curve and the most recent prior business day was returned (a `notes` entry says so).
- `delay` is always `eod`: Treasury publishes the par curve once per business day.
- Endpoints: the Treasury XML Atom feed for the month
  (`.../interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=YYYYMM`),
  with the yearly CSV download
  (`.../interest-rates/daily-treasury-rates.csv/YYYY/all?...&_format=csv`) as fallback
  when the XML feed fails or cannot be parsed.

### `macro_series(series, start?, end?, frequency?, aggregation?, limit?)`

FRED observations for one series. **Requires `EVA_FINANCE_FRED_API_KEY`.**

`series` is any FRED series ID (`UNRATE`, `DGS10`, `T10Y2Y`, `MORTGAGE30US`, ...) or one
of the friendly names below (case-insensitive, spaces or underscores):

| Friendly names | FRED ID | Name | Units |
| --- | --- | --- | --- |
| `fed_funds`, `federal_funds`, `policy_rate`, `interest_rate` | `DFF` | Effective Federal Funds Rate | percent |
| `10y`, `10y_treasury`, `10_year_treasury`, `ten_year` | `DGS10` | 10-Year Treasury Constant Maturity | percent |
| `cpi`, `inflation`, `headline_cpi`, `consumer_price_index` | `CPIAUCSL` | CPI for All Urban Consumers: All Items | index (1982-1984=100) |
| `core_pce`, `pce`, `core_pce_price_index`, `core_inflation` | `PCEPILFE` | Core PCE Price Index | index |
| `unemployment`, `unemployment_rate`, `jobless_rate`, `u3` | `UNRATE` | Unemployment Rate | percent |
| `payrolls`, `nonfarm_payrolls`, `nonfarm`, `jobs` | `PAYEMS` | All Employees, Total Nonfarm | thousands of persons |
| `claims`, `initial_claims`, `jobless_claims` | `ICSA` | Initial Claims | persons (weekly) |
| `real_gdp`, `gdp`, `real_gross_domestic_product` | `GDPC1` | Real Gross Domestic Product | billions of chained dollars (SAAR) |

- `start`, `end` — optional ISO dates passed as FRED `observation_start` /
  `observation_end`; `start` must be on or before `end`.
- `frequency` — optional resample: `d`, `w`, `m`, `q`, `sa`, `a` (or daily, weekly,
  monthly, quarterly, semiannual, annual). Omit for FRED's native frequency.
- `aggregation` — optional `avg`, `sum` or `eop`, only with `frequency`. Defaults by
  series kind: rates (`DFF`, `DGS10`, `UNRATE`) → `avg`; flows (`ICSA`) → `sum`;
  levels/indexes (`CPIAUCSL`, `PCEPILFE`, `PAYEMS`, `GDPC1`, unknown series) → `eop`.
- `limit` — 1–5000, default 120. Without `start`, the most recent `limit` observations
  are requested; output is always sorted ascending by date.
- Result: `{status, series_id, name, friendly_name, units, frequency, aggregation,
  observations: [{date, value}], count, missing_values, observation_range,
  requested_range, source: "fred", source_name, fetched_at, notes}`.
- FRED's missing marker `.` is preserved as `null` (and counted in `missing_values`), so
  `observations` mirrors the published series; numeric summaries drop nulls.
- Errors: 400 missing/invalid API key, unknown series, 429 rate limit and 5xx outages
  become distinct `ToolError` messages with the key scrubbed; a policy refusal from
  `services.http` is reported as `reason: "blocked"`.

### `macro_series_search(query, limit=10)`

FRED `series/search` by text (`order_by=search_rank`). Requires the FRED key.
Result: `{status, query, count, returned, results: [{series_id, title, units, frequency,
seasonal_adjustment, observation_start, observation_end, last_updated, popularity}],
source, fetched_at, notes}`. `count` is FRED's total match count. `limit` 1–50.

### `macro_dashboard()`

Recession-watch snapshot combining the keyless Treasury curve with FRED series when a
key is configured. No arguments.

Result: `{generated_at, fred_key_configured, yield_curve, recession_watch, labour,
inflation, policy_rate, notes, disclosure}`.

- `yield_curve` — the `macro_yield_curve` result (status `ok`), or
  `{status: "unavailable", error}` if Treasury failed.
- `labour.unemployment` — UNRATE: `latest`, `change_1m/3m/12m` (pp), `trend`
  (`rising` if 3-month change ≥ +0.1 pp, `falling` if ≤ −0.1 pp, else `stable`), and
  `sahm`: **Sahm-rule-style check** = current 3-month average minus the minimum of the
  previous 12 three-month averages. `status: "ok"` with `value`, `threshold` (setting,
  default 0.50 pp), `triggered` only when at least 15 monthly observations exist;
  otherwise `status: "insufficient_history"` with `months_available` / `months_needed`.
  Missing monthly values are dropped before counting; windows use the remaining
  observations in date order.
- `labour.claims` — ICSA: `latest`, `average_4w`, `previous_4w_average`, `change_4w`,
  `pct_change_4w`, `trend` (`rising` ≥ +5 %, `falling` ≤ −5 %, else `stable`).
- `labour.payrolls` — PAYEMS: `level_thousands`, `change_thousands` (latest month minus
  prior month).
- `inflation.cpi` (CPIAUCSL) and `inflation.core_pce` (PCEPILFE): `yoy_pct` (latest
  index vs the same calendar month one year earlier) and `mom_pct`; requires 13 monthly
  observations and the prior-year month to be present, else `insufficient_history`.
- `policy_rate` — DFF: latest effective federal funds rate.
- Every FRED section is `{status: "ok"|"unavailable"|"insufficient_history", series_id,
  name, ...}`. When the key is missing each section is `{status: "unavailable",
  reason: "missing_api_key", error: "..."}`. When a single series request fails, only
  that section is unavailable; the rest of the dashboard still computes.
- `recession_watch.signals` — `yield_curve_inversion` and `sahm_rule` entries with
  `status`, `triggered` (true/false/null), `as_of`, `detail`, plus `flagged` and
  `evaluated` counts. Signals are descriptive checks on published data, not a forecast
  or a recession call.
- If no source returns usable data the tool returns a `ToolError`.

## CLI

```bash
eva macro                                  # usage
eva macro yield-curve                      # table + spreads + source/as-of
eva macro yield-curve --date 2026-12-27    # prior-business-day fallback is labelled
eva macro dashboard                        # recession-watch snapshot
eva macro series UNRATE --limit 24         # FRED (needs key); prints latest 40 rows max
eva macro series core_pce --start 2025-01-01 --end 2026-11-01 --frequency monthly
```

CLI errors (missing key, bad date, provider failure) print the message and exit 1.
The CLI renders the latest 40 observations of a series (use `--start`/`--end`/`--limit`
to narrow the fetch); the tool returns the full requested list.

## Settings (`plugin.yaml` `config_schema`)

| Key | Default | Meaning |
| --- | --- | --- |
| `cache_ttl_seconds` | `900` | Seconds a fetched Treasury/FRED response stays cached (max 86400). `0` disables caching. |
| `sahm_threshold` | `0.5` | Threshold (pp) for the dashboard's Sahm-rule-style check. |

Set with `eva config set --force plugins.entries.macro-data.settings.<key> <value>`.

## Keys and secrets

`EVA_FINANCE_FRED_API_KEY` is declared under `optional_env` in `plugin.yaml`. The plugin
reads it with `services.secrets.get("EVA_FINANCE_FRED_API_KEY")` and falls back to the
process environment when that returns nothing. The key is placed only in FRED query
strings; it is never logged, never included in tool results, and is scrubbed from error
messages (`[REDACTED]`, including `api_key=...` values). Treasury endpoints need no key.
Free FRED keys are personal-use under FRED's terms; the operator is responsible for them.

## Network, files and disclosure

- **Hosts contacted**: `home.treasury.gov` (yield-curve XML for a month and yearly CSV
  fallback) and `api.stlouisfed.org` (`/fred/series/observations`, `/fred/series/search`)
  only when `macro_series`, `macro_series_search` or a keyed `macro_dashboard` is called.
  Requests go only through `services.http.request` (the SDK host applies the profile's
  network policy and public-address checks); there is no urllib/requests fallback.
- **Files**: one SQLite cache, `<services.data_dir>/macro-cache.sqlite3` (table `cache`,
  JSON values, TTL). Before reading or creating it the plugin asks
  `services.policy.check_read` / `check_write`; a refusal is honoured and the request
  still works without a cache. Nothing else is written. No `.env` or config files are
  read or modified directly.
- **Subprocesses**: none. **Telemetry / background work / self-updating**: none.
- **Data honesty**: values are shown as published by the Treasury and FRED (FRED `.`
  becomes `null`); no data is synthesised, interpolated or filled in. A Treasury date
  with no published curve falls back to the prior business day and says so via
  `as_of`/`exact_match`/`notes`. Missing FRED series or a missing key become explicit
  errors / `unavailable` sections.
- **Not investment advice.** The dashboard's signals are descriptive checks on public
  data, not forecasts or recommendations.

## Live verification and test fixtures

Verified from the NetBSD 11.1 host on 2026-12-31:

| Endpoint | Result |
| --- | --- |
| `home.treasury.gov/.../pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=202612` | HTTP 200, 22 entries (2026-12-01 .. 2026-12-31) |
| `home.treasury.gov/.../daily-treasury-rates.csv/2026/all?...&_format=csv` | HTTP 200, 2026 rows |
| `api.stlouisfed.org/fred/series/observations?series_id=DGS10&file_type=json` (no key) | HTTP 400 `Variable api_key is not set` |
| `api.stlouisfed.org/fred/series/observations?series_id=UNRATE&api_key=INVALID...` | HTTP 400 invalid API key -> mapped to `invalid_api_key`, key scrubbed |
| `fred.stlouisfed.org/graph/fredgraph.csv?id=<series>` | HTTP 200 (used only to build fixtures; not used by the plugin) |

No FRED API key was available on the build host, so a successful FRED API response could
not be captured live. The FRED JSON fixtures therefore use FRED's documented
observations/search envelopes populated with the **real series values** captured from
FRED's public `fredgraph.csv` download for those series on 2026-12-31 (last 24 months
for UNRATE/CPIAUCSL/PCEPILFE, 24 weeks for ICSA, 14 months for PAYEMS, 5 days for DFF,
30 days for DGS10 including the 2026-12-25 missing value). `fred_error_missing_key.json`
is the real API answer; `fred_error_bad_series.json` and `fred_error_invalid_key.json`
use FRED's documented error messages and were exercised live with an invalid key.
Treasury fixtures (`treasury_curve_202612.xml`, `treasury_curve_2026.csv`) are trimmed
real responses (last 5 business days of December 2026). Tests are fully offline: HTTP is
stubbed with `FakeHttp` wired into `FakeServices(http=...)`.

## Layout

```
__init__.py       SDK surface: 4 tools + CLI commands
macro_service.py  profile plumbing, services.http transport, cache, dashboard orchestration
treasury.py       Treasury endpoints, XML/CSV parsing, curve + spread building
fred.py           FRED catalog/friendly names, URL building, parsing, error mapping
analysis.py       pure summaries: Sahm-style rule, trends, YoY, dashboard assembly
cache.py          policy-checked SQLite cache under services.data_dir
tools.py          ToolParams models + ToolError mapping
cli.py            eva macro yield-curve | dashboard | series formatting
tests/            offline pytest suite + trimmed real fixtures
```

## Tests and validation

```bash
# offline suite (HTTP stubbed; fixtures under tests/fixtures)
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/macro-data/tests -q

cd /srv
eva plugins manifest /srv/eva-market/plugins/macro-data --check
eva plugins validate /srv/eva-market/plugins/macro-data --require-sdk
eva plugins doctor /srv/eva-market/plugins/macro-data
```

## License

MIT © Akita Labs. Original code; no upstream project.
