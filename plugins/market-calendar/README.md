# Market Calendar

One combined financial calendar for Eva: Federal Reserve FOMC meetings, US macro
release dates from FRED, Nasdaq earnings and dividends, a merged day-by-day agenda,
and one-shot Eva cron reminders. Stdlib only; runs on NetBSD, FreeBSD (including
Adamantium), Linux and macOS/Windows wherever Eva runs.

- **Tools** (toolset `mkt_calendar`): `calendar_fomc`, `calendar_releases`,
  `calendar_earnings`, `calendar_dividends`, `calendar_agenda`, `calendar_reminders`
- **CLI**: `eva mkt-calendar agenda | fomc | releases | earnings | dividends | reminders`
- **Network**: `www.federalreserve.gov` (FOMC calendar, keyless),
  `api.stlouisfed.org` (FRED, optional free key `EVA_FINANCE_FRED_API_KEY`),
  `api.nasdaq.com` (earnings/dividends calendars and per-symbol dividend yields,
  keyless), only through `services.http.request`
- **Storage**: one SQLite database, `market-calendar.sqlite3` (response cache + reminder
  metadata, WAL mode with transient `-wal`/`-shm` sidecars), under `services.data_dir`
- **Cron**: creates one-shot Eva cron jobs only when you call `calendar_reminders` or
  `eva mkt-calendar reminders create`
- **No subprocesses, no telemetry, no background polling, no self-updating.**
  Not investment advice.

## Quick start

```bash
eva mkt-calendar fomc                              # upcoming + past FOMC meetings
eva mkt-calendar agenda --days 14                  # FOMC + releases + earnings + dividends by day
eva mkt-calendar releases --days-ahead 30          # FRED macro release calendar (needs key)
eva mkt-calendar releases --release CPI --start 2027-01-01 --end 2027-12-31
eva mkt-calendar earnings --start 2027-01-28       # Nasdaq earnings for one day
eva mkt-calendar earnings --start 2027-01-04 --end 2027-01-08 --symbol NVDA
eva mkt-calendar dividends --start 2027-01-14 --symbol JOUT
eva mkt-calendar reminders list
eva mkt-calendar reminders create --kind fomc
eva mkt-calendar reminders create --kind earnings --symbol NVDA
eva mkt-calendar reminders create --kind custom --date 2027-01-15 --time 09:00 --title "Review portfolio"
eva mkt-calendar reminders delete --id <job-id>
```

### FRED key

`calendar_releases` and the `releases` section of `calendar_agenda` need a free FRED
key. Add `EVA_FINANCE_FRED_API_KEY` to the profile's `.env` (or let Eva's secret prompt
store it); it is declared under `optional_env`:

```bash
# .env: EVA_FINANCE_FRED_API_KEY=<32-char lowercase key from
#       https://fred.stlouisfed.org/docs/api/api_key.html>
```

Without the key, `calendar_releases` returns a clear tool error with reason
`missing_api_key` naming `EVA_FINANCE_FRED_API_KEY` (never fabricated data), while
`calendar_fomc`, `calendar_earnings`, `calendar_dividends` and the other sections of
`calendar_agenda` keep working; the agenda marks `sources.releases.status`
`unavailable` and still returns everything else.

## Tools

All tools are SDK `ToolParams` handlers in toolset `mkt_calendar`. Success returns a
JSON-serialisable dict; expected failures return a `ToolError` with a `reason`
(`invalid_arguments`, `missing_api_key`, `invalid_api_key`, `rate_limited`, `blocked`,
`refused`, `not_found`, `no_data`, `parse`, `time_in_past`, `cron_unavailable`,
`cron_denied`, `cron_failed`, `unavailable`).

### `calendar_fomc(lookahead_days?, lookback_days?)`

Reads the Federal Reserve Board's official FOMC calendar page
(`https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm`), keyless.
`lookahead_days` defaults to 365 and `lookback_days` to 365 (both 0-1825); a meeting
that overlaps the window is included, sorted ascending by start date. Set
`lookback_days=0` for upcoming meetings only.

Each meeting: `start_date`, `end_date`, `label` (`January 26-27, 2027`,
`April 30 - May 1, 2024` for cross-month meetings), `year`, `month`, `sep` (true for
meetings associated with a Summary of Economic Projections), `status` (`upcoming`,
`in_progress`, `statement_released`, `minutes_released`, `past`), `days_until` (to the
decision day) and `days_until_start`, `statement_available`, `minutes_available`,
`statement_url`, `statement_pdf_url`, `implementation_note_url`,
`press_conference_url`, `projection_materials_url`, `projection_materials_pdf_url`,
`longer_run_goals_url`, `minutes_url`, `minutes_pdf_url`, `minutes_released` (the
`(Released ...)` date when known) and `note` (e.g. `notation vote`,
`Monetary Policy Strategy Meeting`).

Result: `{status, source: "federalreserve", source_name, source_url, fetched_at, as_of,
window, count, upcoming_count, past_count, next_meeting, meetings, years_available,
cache, notes}`. The page currently carries 2021-2027 panels (checked live 2027-01-01),
including the next year's panel; nothing is scraped from other pages. Dates are
published by the Federal Reserve and are tentative until confirmed. Not investment
advice.

### `calendar_releases(start?, end?, days_ahead?, days_back?, release?, limit?)`

Reads FRED `fred/releases/dates` with `file_type=json`,
`include_release_dates_with_no_data=true` (so future dates are included) and
`realtime_start`/`realtime_end` set to the window. **Requires
`EVA_FINANCE_FRED_API_KEY`.**

Window rules: with no dates the window is today..today+`days_ahead` (default from
`default_lookahead_days`, 14; max 366) minus `days_back` (default 0); with only `start`
it runs for `days_ahead` days; with only `end` it runs from `end` minus `days_back`;
`start` + `end` are used as given (max span 366 days).

`release` filters by friendly tag — `CPI` (10), `PPI` (46), `JOBS` (50, Employment
Situation), `FOMC` (101, FOMC Press Release), `GDP` (53), `PCE` (54, Personal Income
and Outlays), `JOLTS` (192), `RETAIL` (9), `CLAIMS` (180), `TRADE` (51),
`IMPORT_EXPORT_PRICES` (188) — by FRED `release_id`, or by a substring of the FRED
release name. A filter with no matches returns `count: 0` and a note.

Each row: `date`, `release_id`, `release_name`, `label` (friendly tag or null),
`category` (`inflation`, `employment`, `rates`, `growth`, `consumer`, `trade`,
`other`), `days_until`. Result: `{status, source: "fred", source_name, source_url,
fetched_at, as_of, window, filter, count, returned, truncated, releases, cache, notes}`.
FRED's `releases/dates` carries dates only (no release times) and FRED notes that
release dates are published by the data sources and may not match when data appears on
FRED. The plugin scrubs the key from every result and error message and pages through
up to 5,000 rows. Not investment advice.

### `calendar_earnings(start?, end?, days_ahead?, symbol?, limit?)`

Reads Nasdaq's public earnings calendar (`api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD`)
one date per request, cached in SQLite (default TTL 900 s). Keyless. Browser-like
`User-Agent`, `Accept`, `Origin` and `Referer` headers are sent because Nasdaq's
endpoint stalls bare clients.

Window: `start`/`end` ISO dates or `days_ahead` (0-30; at most 31 days inclusive). With
only `start`, that single date is returned; with no dates, `default_lookahead_days`
(default 14 days) from today. `symbol` filters one ticker; `limit` caps rows (default
500, max 5000).

Each row: `date`, `symbol`, `name`, `market_cap` (USD number) + `market_cap_display`,
`eps_forecast` (consensus EPS forecast as published; null when Nasdaq gives none) +
`eps_forecast_display`, `eps_estimate_count`, `time_of_day` (`pre-market`,
`after-hours`, `during-market`, or null), `time_raw`, `fiscal_quarter_ending`,
`last_year_eps`, `last_year_report_date`. Sorted by date, then market cap descending.

Result: `{status ("ok"|"partial"), source: "nasdaq", source_name, source_url, fetched_at,
as_of, window, symbol, count, returned, truncated, days_queried, days_with_data,
earnings, errors, cache, notes}`. If some dates fail, the rest are returned with status
`partial` and `errors` naming each date; if every queried date fails, the tool returns a
`ToolError`. An empty calendar is reported with `count: 0` and a clear note. Earnings
dates and forecasts can change. Not investment advice.

### `calendar_dividends(start?, end?, days_ahead?, symbol?, include_yield?, limit?)`

Reads Nasdaq's public dividends calendar
(`api.nasdaq.com/api/calendar/dividends?date=YYYY-MM-DD`) one date per request, cached
(default TTL 900 s). Keyless, same browser-like headers. Window/symbol/limit rules match
`calendar_earnings`.

Each row: `date` (the calendar date), `symbol`, `name`, `ex_date`, `record_date`,
`pay_date`, `announcement_date`, `dividend` (amount per share), `annual_dividend_indicated`,
`yield` (percent or null) and `yield_source` (`nasdaq_quote` or null).

**Yield:** Nasdaq's calendar endpoint does not publish a yield. By default the plugin
looks up the latest published yield on Nasdaq's per-symbol dividend page
(`api.nasdaq.com/api/quote/<SYMBOL>/dividends?assetclass=stocks`) for up to
`yield_lookup_limit` symbols per call (default 10; range 0-50) and fills `yield` for
those rows; the rest stay null with a note. Pass `include_yield=false` to skip those
extra requests. Yields are as published and can be stale.

Result adds `yield_lookups` (`enabled`, `lookup_limit`, `looked_up`, `available`,
`rows_without_yield`, `errors`). Partial failures behave like `calendar_earnings`.
Dividend dates and amounts can change or be cancelled. Not investment advice.

### `calendar_agenda(start?, days?, include?)`

Merges FOMC meetings, FRED release dates, Nasdaq earnings and Nasdaq dividends into one
window grouped by day (`start` defaults today; `days` defaults `default_lookahead_days`,
max 31; `include` is a comma-separated subset of `fomc,releases,earnings,dividends`,
default all).

Result: `{status ("ok"|"partial"), generated_at, as_of, window, include, counts
(per category + total), days: [{date, weekday, event_count, counts, events}], sources:
{name: {status, count, reason?, message?, ...}}, notes, disclosure}`. Only days with
events are listed, sorted ascending. Events carry `category` and `type`:

- `fomc` — `fomc_meeting`: title, start_date, end_date, status, sep,
  statement_available, minutes_available, note; placed on the decision day when it is in
  the window.
- `releases` — `macro_release`: title (`JOBS: Employment Situation`), release_id,
  release_name, label, release_category.
- `earnings` — `earnings`: title, symbol, name, time_of_day, eps_forecast, market_cap.
- `dividends` — `dividend`: title, symbol, name, dividend, pay_date, yield (always null
  here: the agenda skips per-symbol yield lookups for speed; use `calendar_dividends`).

A source that is unavailable (e.g. FRED without a key) appears in `sources` with
`status: "unavailable"`, `reason: "missing_api_key"` and the rest of the agenda still
returns; if every requested source fails the tool returns a `ToolError`. An empty window
returns counts of 0 with a note. Not investment advice.

### `calendar_reminders(action, kind?, symbol?, date?, time?, title?, minutes_before?, reminder_id?, deliver?, days_ahead?)`

Creates, lists or deletes one-shot Eva cron reminders through `services.cron`. A
reminder is a one-shot cron job scheduled at a naive ISO timestamp in the reminder's
IANA timezone (`reminder_timezone`, default `America/New_York`); its prompt text is the
reminder message, so it fires exactly once and Eva delivers the reply.

`action="create"` requires `kind`:

- `fomc` — the next FOMC meeting (or the meeting covering `date`). Default reminder is
  `minutes_before` (default 30) before 14:00 ET on the decision day (13:30 ET);
  `time="HH:MM"` overrides.
- `earnings` — `symbol` required. Without `date`, scans Nasdaq's earnings calendar from
  today for up to `days_ahead` days (default 30, max 31) and uses the first listing;
  `date` targets a specific date. Default reminder is `minutes_before` before 09:30 for
  pre-market/unknown or 16:00 for after-hours earnings; `time` overrides.
- `custom` — `date` and `title` required; `time` defaults to `default_reminder_time`
  (08:30) in the reminder timezone.

`deliver` sets the Eva cron delivery target (else the `reminder_deliver` setting or
Eva's default). Past times are refused with reason `time_in_past`; cron permission
refusals map to `cron_denied`; a missing cron service maps to `cron_unavailable`.

`action="list"` returns this plugin's reminder jobs merged with the plugin's SQLite
metadata: job_id, name, kind, title, symbol, event_date, event_time, timezone, state,
schedule, next_run_at, last_run_at, last_status, deliver, prompt, created_at, managed.
`action="delete"` takes `reminder_id` (the cron job id or a unique prefix) and removes
the job from Eva's cron store plus its metadata. Not investment advice.

## CLI

```bash
eva mkt-calendar agenda [--start DATE] [--days N] [--include LIST]
eva mkt-calendar fomc [--lookahead-days N] [--lookback-days N]
eva mkt-calendar releases [--start DATE] [--end DATE] [--days-ahead N] [--days-back N] [--release NAME] [--limit N]
eva mkt-calendar earnings [--start DATE] [--end DATE] [--days-ahead N] [--symbol SYM] [--limit N]
eva mkt-calendar dividends [--start DATE] [--end DATE] [--days-ahead N] [--symbol SYM] [--limit N] [--no-yield]
eva mkt-calendar reminders [list|create|delete] [--kind fomc|earnings|custom] [--symbol SYM]
       [--date DATE] [--time HH:MM] [--title TEXT] [--minutes-before N] [--id JOB_ID]
       [--deliver TARGET] [--days-ahead N]
```

CLI errors (bad dates, missing FRED key, provider failure, cron refusal) print the
message and exit 1. The CLI caps long earnings/dividend/agenda listings for readability;
use the tools for complete JSON.

## Settings (`plugin.yaml` `config_schema`)

| Key | Default | Meaning |
| --- | --- | --- |
| `cache_ttl_seconds` | `900` | Nasdaq earnings/dividends/quote cache TTL in seconds (max 86400; 0 disables). |
| `fomc_cache_ttl_seconds` | `21600` | FOMC calendar cache TTL in seconds (max 86400; 0 disables). |
| `fred_cache_ttl_seconds` | `3600` | FRED release cache TTL in seconds (max 86400; 0 disables). |
| `default_lookahead_days` | `14` | Default upcoming window for `calendar_agenda` and for `calendar_earnings`/`calendar_dividends` with no dates (1-31). |
| `yield_lookup_limit` | `10` | Max dividend symbols whose yield is looked up per `calendar_dividends` call (0-50; 0 leaves yields null). |
| `default_reminder_minutes_before` | `30` | Default lead time before the FOMC statement (14:00 ET) / earnings anchor (09:30 or 16:00). |
| `default_reminder_time` | `08:30` | Default time HH:MM for `kind=custom` reminders. |
| `reminder_timezone` | `America/New_York` | IANA timezone reminder times are read in. |
| `reminder_deliver` | `""` | Cron delivery target for created reminders; empty uses Eva's default. |

Set with `eva config set --force plugins.entries.market-calendar.settings.<key> <value>`.
Caches survive restarts; a failed refetch falls back to a stale cached value with a
note and `cache.stale: true`.

## Keys and secrets

`EVA_FINANCE_FRED_API_KEY` is declared under `optional_env`. The plugin reads it with
`services.secrets.get("EVA_FINANCE_FRED_API_KEY")` and falls back to the process
environment when that returns nothing. The key is placed only in FRED query strings; it
is never logged, never included in tool results, and is scrubbed from error messages
(`api_key=[REDACTED]`). The Federal Reserve and Nasdaq endpoints need no key.

## Network, files and disclosure

- **Hosts contacted** (HTTPS GET only, through `services.http.request`):
  - `www.federalreserve.gov/monetarypolicy/fomccalendars.htm` — FOMC calendar HTML.
  - `api.stlouisfed.org/fred/releases/dates` — FRED release dates (key in query string).
  - `api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD`,
    `api.nasdaq.com/api/calendar/dividends?date=YYYY-MM-DD`, and
    `api.nasdaq.com/api/quote/<SYMBOL>/dividends?assetclass=stocks` for yields.
  - Nasdaq requests carry browser-like `User-Agent`, `Accept`, `Origin`, `Referer` and
    `sec-ch-*` headers; the public endpoint resets or stalls bare clients. Nasdaq's API
    is undocumented and may change or refuse requests; the plugin reports that honestly
    as a tool error instead of inventing data.
- **Files written**: one SQLite database, `market-calendar.sqlite3`, plus SQLite's
  transient `-wal`/`-shm` sidecars (WAL mode), under `services.data_dir` (creates the
  directory on demand), path-checked through `services.policy.check_read`/`check_write`.
  Nothing else is written. If policy denies
  the path the plugin keeps working without a cache or reminder metadata.
- **Cron**: `calendar_reminders` (`action=create`) and `eva mkt-calendar reminders
  create` create one-shot Eva cron jobs via `services.cron`; delete removes them. The
  plugin never schedules recurring jobs on its own and runs no background polling.
- **No subprocesses, no telemetry, no self-updater.**
- **Data honesty**: dates, forecasts and dividends are as published by the Federal
  Reserve, FRED and Nasdaq, may be delayed, revised, empty or unavailable; Nasdaq's
  calendar has no yield field (yields come from a separate per-symbol page and can be
  stale); FRED's release dates carry no times. Nothing here is investment advice.

## Data sources and fixtures

Live endpoints were verified with curl on 2027-01-01 (NetBSD 11.1):

- FOMC calendar page: HTTP 200; 2021-2027 panels, 2027 has 8 meetings (Jan 26-27,
  Mar 16-17, Apr 27-28, Jun 8-9, Jul 27-28, Sep 14-15, Oct 26-27, Nov 16-17). The
  trimmed fixture keeps the 2025-2027 panels.
- Nasdaq earnings calendar (2027-01-28, 2027-01-04) and dividends calendar
  (2027-01-14, 2027-01-04) plus the JOUT per-symbol dividend quote: HTTP 200 only with
  browser-like headers (bare curl was reset/timed out).
- FRED `releases/dates`: `api.stlouisfed.org` reachable, but no FRED API key exists on
  this host, so the fixture uses FRED's documented JSON envelope
  (`realtime_start`, `realtime_end`, `order_by`, `sort_order`, `count`, `offset`,
  `limit`, `release_dates`) filled with real 2027 release dates from official sources:
  BLS 2027 schedule for CPI/PPI/JOBS/Import-Export Prices/JOLTS, BEA `release_dates.json`
  for GDP and Personal Income and Outlays, and the Federal Reserve 2027 FOMC calendar
  for FOMC Press Release statement days. The error envelope (400 invalid key) was
  verified live against FRED. See `tests/fixtures/SOURCES.md` for details.

## Compatibility and tests

Stdlib only (`sqlite3`, `urllib`, `html`, `zoneinfo`, `json`, `datetime`) — no
third-party dependencies and no `platforms:` allowlist, so the plugin runs on NetBSD,
FreeBSD, Adamantium, Linux, macOS and Windows wherever Eva runs. Reminder times require
the system IANA timezone database (present on NetBSD/FreeBSD/Linux; `zoneinfo` falls
back to UTC only if a zone name is unknown).

Offline test suite (96 tests) with `TestHost`/`FakeServices`, a `FakeHttp` responder
over trimmed real fixtures and a `FakeCron`:

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/market-calendar/tests -q
```

## Known limitations

- FRED `releases/dates` gives release dates only (no times, no consensus/actual values);
  the plugin does not fetch series observations.
- Nasdaq's earnings calendar covers Nasdaq-listed companies as published by Nasdaq; its
  dividend calendar has no yield field, so yields come from one extra request per symbol
  (capped) and are latest-published values.
- The FOMC parser reads the single `fomccalendars.htm` page; if the Federal Reserve
  moves future-year meetings to a separate page, the fixture and parser need updating.
- Reminders depend on Eva's cron scheduler running in the profile; they are one-shot
  cron jobs, so delivery follows Eva's cron delivery rules.
- The FRED test fixture is synthetic-envelope + real official dates (no key on the build
  host); the live FRED path is exercised by the same parser only when a key is configured.
