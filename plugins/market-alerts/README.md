# Market Alerts (Eva plugin)

Watchlists plus a persistent rule engine over quotes and indicators, with dedupe/cooldown,
optional quiet hours and cron-ready alert text. The last first-party plugin of the Eva
finance suite (`markets` supplies data, `market-alerts` watches it).

- **Tools** (toolset `alerts`): `alerts_watch`, `alerts_rule`, `alerts_check`, `alerts_history`
- **CLI**: `eva alerts watch | rule | check | history | schedule`
- **Keyless:** crypto (Coinbase Exchange, Kraken fallback) and FX (Frankfurter, ECB fallback)
- **Equities:** with your own free key (Finnhub, Twelve Data, FMP or Alpha Vantage)
- **Storage:** one SQLite file, `market-alerts.sqlite3`, under `services.data_dir`
- **No subprocesses, no telemetry, no background work, no self-updating.** The plugin
  never pushes a notification: `alerts_check` returns ready-to-send text and logs it.
  Not investment advice.

Original MIT code by Akita Labs (no upstream project).

## Install

```bash
eva plugins install market-alerts --enable
```

Local checkout (before the catalog pin exists):

```bash
eva plugins validate /srv/eva-market/plugins/market-alerts --require-sdk
eva plugins doctor   /srv/eva-market/plugins/market-alerts
```

## Quick start

```bash
# 1. Watch symbols / FX pairs (optional label; asset class is auto-detected)
eva alerts watch add BTC-USD --label "Bitcoin"
eva alerts watch add EUR/USD --label "Euro"
eva alerts watch add AAPL    --label "Apple"       # needs an EVA_FINANCE_* key

# 2. Add rules bound to a watch
eva alerts rule add --symbol BTC-USD --type price_above  --threshold 100000 --label "BTC breakout"
eva alerts rule add --symbol BTC-USD --type rsi_below    --threshold 30 --period 14 --interval 1h
eva alerts rule add --symbol ETH-USD --type sma_cross    --fast 50 --slow 200 --direction golden
eva alerts rule add --symbol BTC-USD --type volume_spike --multiplier 3 --avg-period 20
eva alerts rule add --symbol BTC-USD --type high_52w
eva alerts rule add --symbol EUR/USD --type price_below  --threshold 1.00

# 3. Evaluate now (prints a summary, or only the ready-to-send text)
eva alerts check
eva alerts check --text

# 4. Recent alert log (what alerts_check emitted)
eva alerts history --limit 20

# 5. Print the recommended Eva cron job that runs the check and delivers the text
eva alerts schedule --minutes 15 --deliver telegram
```

`eva alerts schedule` only prints the job; run the `eva cron create ...` command it shows
to actually schedule it. The recommended job prompt tells the agent to call
`alerts_check` and reply with its `text`, or with only `[SILENT]` when `text` is empty
(so Eva cron sends nothing on quiet checks). Nothing is pushed by the plugin itself.

## Tools (`alerts` toolset)

All tools are SDK `ToolParams` handlers. Success returns a JSON-serialisable dict; expected
failures return `ToolError` with a `reason` (`invalid_arguments`, `not_found`, `policy`,
`storage`, `unavailable`, `no_data`). The SDK schema is strict (`extra` keys and type
mismatches are rejected before the handler runs).

| Tool | Arguments | Returns |
|---|---|---|
| `alerts_watch` | `action` (`list`/`add`/`remove`; default `list`), `symbol`, `asset_class` (`auto`/`crypto`/`fx`/`equity`; default `auto`), `label`, `watch_id` | `list`: `{watches: [{id, symbol, asset_class, label, created_at, rule_count, enabled_rules}], count}`. `add`: `{created, watch}` (adding an existing symbol returns `created: false` and updates its label). `remove`: `{removed, rules_removed}` — removing a watch deletes its rules |
| `alerts_rule` | `action` (`list`/`add`/`update`/`remove`; default `list`), `rule_id`, `watch_id`, `symbol`, `type`, `label`, `threshold`, `period`, `interval`, `fast`, `slow`, `direction`, `multiplier`, `avg_period`, `lookback_days`, `cooldown_minutes`, `respect_quiet_hours`, `enabled` | `list`: `{rules: [...], count}` (optional `symbol`/`watch_id` filter). `add`/`update`: `{rule}`. `remove`: `{removed}`. Each rule carries id, watch_id, symbol, asset_class, type, label, params, condition, cooldown_minutes (effective) + cooldown_explicit, respect_quiet_hours, enabled, state (`ok`/`triggered`/`pending`), last_value, last_alert_type, last_alert_at, last_triggered_at, last_checked_at, last_note, pending_since, timestamps |
| `alerts_check` | `symbol` (optional — evaluate only that watch's rules) | See the result shape below |
| `alerts_history` | `limit` (1-200, default 20), `symbol`, `type` (`triggered`/`still_triggered`/`resolved`), `since_hours` (1-8760) | `{alerts: [{id, rule_id, watch_id, symbol, rule_type, type, condition, value, note, message, deferred, at}], count, filters, note}` — newest first; the log of emitted alert text, not a delivery receipt |

### `alerts_check` result

```jsonc
{
  "checked_at": "2026-12-31T20:46:30Z",
  "quiet_hours": {"active": false, "configured": true, "start": "22:00", "end": "07:00",
                  "timezone": "UTC", "local_time": "2026-12-31T20:46:30+00:00", "note": null},
  "settings": {"default_cooldown_minutes": 60, "timezone": "UTC"},
  "watches_checked": 1, "rules_checked": 2, "rules_evaluated": 2, "alerts_count": 1,
  "alerts": [ /* emitted this run: {id, type, rule_id, watch_id, symbol, label, rule_type,
                 condition, value, note, message, at, deferred} */ ],
  "triggered": [ /* every rule whose condition is true now: rule_id, watch_id, symbol, label,
                    rule_type, condition, value, alert_emitted, suppressed */ ],
  "dedupe": [ /* one row per enabled rule: rule_id, symbol, rule_type, state
                 (ok|triggered|pending|unknown), last_value, last_checked_at,
                 last_alert_type, last_alert_at, next_repeat_at, cooldown_minutes,
                 pending_since, last_note, suppressed */ ],
  "suppressed": [ /* {rule_id, symbol, rule_type, reason, detail}; reason is
                     cooldown | quiet_hours | dedupe_event | pending_resolved */ ],
  "skipped": [ /* {rule_id, symbol, rule_type, reason}: missing quote field, insufficient
                  history, FX history unsupported, ... never guessed */ ],
  "errors": [ /* per-symbol failures {symbol, source: "quote"|"history", interval?, error} */ ],
  "text": "Market alerts: 1 alert(s) (1 triggered, 0 resolved)\n- [TRIGGERED] ...",
  "delivery": {"pushed": false, "note": "This plugin does not push notifications. ..."}
}
```

- Other symbols still run when one symbol's data fails: the failed symbol's rules are
  reported in `errors` + `skipped` and keep their previous state; no stale cache is used
  for evaluation after a failed refresh (fresh cache entries are reused within their TTL).
- `text` is empty when nothing is due, otherwise one header line plus one line per alert
  (up to 50 lines, then `...and N more.`). It is logged in `alerts_history`.
- `note` on every evaluation carries the provider, the delay label (`realtime`, `delayed`
  or `eod`, plus `stale` when the quote's own timestamp is old) and the quote/bar time, so
  freshness is always visible.

## Rule types

Every rule binds to one watch symbol and stores its own params, cooldown and quiet-hours
flag. Defaults in parentheses.

| `type` | Params | Triggers when | Notes |
|---|---|---|---|
| `price_above` | `threshold` (price) | quote price `>= threshold` | keyless crypto/FX; equities with a key |
| `price_below` | `threshold` (price) | quote price `<= threshold` | works on FX too |
| `pct_change_above` | `threshold` (percent points) | day change `>= threshold` (e.g. `5` = +5%) | FX rejected (no day change); crypto day change is derived from daily closes when the quote lacks one |
| `pct_change_below` | `threshold` (percent points) | day change `<= threshold` (e.g. `-5`) | same |
| `rsi_above` | `threshold` 0-100, `period` (14), `interval` (1d) | Wilder RSI `>= threshold` | needs `period + 1` closes |
| `rsi_below` | `threshold` 0-100, `period` (14), `interval` (1d) | Wilder RSI `<= threshold` | flat series → 50, no losses → 100 |
| `sma_cross` | `fast` (50), `slow` (200), `direction` (`golden`), `interval` (1d) | fast SMA crosses above slow (`golden`) or below (`death`) on the latest bar | alerts once per crossing bar (event dedupe by bar time); no `resolved` notice; needs `slow + 1` closes |
| `volume_spike` | `multiplier` (2.0), `avg_period` (20) | latest daily bar's volume `>= multiplier ×` mean volume of the prior `avg_period` daily bars | daily bars only; today's forming bar has partial volume |
| `high_52w` | `lookback_days` (365, 180-400) | price `>=` 52-week high | uses the provider's 52-week range when the quote publishes one (Twelve Data, FMP), else daily bars |
| `low_52w` | `lookback_days` (365, 180-400) | price `<=` 52-week low | same |
| `spread_above` | `threshold` (percent of mid) | `(ask - bid) / mid × 100 >= threshold` | crypto only (Coinbase/Kraken quotes carry bid/ask) |

Validation rules: `fast < slow` (2-500), RSI `period` 2-100, `threshold` > 0 for price,
`-99.99..1e6` for percent, 0-100 for RSI, 0-100 for spread; `avg_period` 2-250, `multiplier`
0.1-1000. Fields that do not apply to the chosen type are rejected. FX watches accept only
`price_above`/`price_below` (daily reference rates have no day change, volume, bid/ask or
keyless history). Equity intraday history needs Twelve Data; daily/weekly/monthly history
also works with FMP or Alpha Vantage. Intervals: crypto `1m, 5m, 15m, 30m, 1h, 4h, 6h, 1d, 1w`;
equity `1m, 5m, 15m, 30m, 1h, 4h, 1d, 1w, 1M`. Aliases like `daily`, `1week`, `monthly` are
accepted.

Rule `type` cannot be changed by `update` — remove and add a new rule. Updating a rule's
params, or toggling `enabled`, clears its dedupe state so the next check starts fresh.
`cooldown_minutes` omitted means "use the plugin's `default_cooldown_minutes`"; `0` means
"never repeat while still triggered".

## Dedupe, cooldown and quiet hours

Per rule, on each `alerts_check`:

- **ok → triggered** — emits one `triggered` alert and sets `last_alert_at`.
- **triggered → still triggered** — silent until the rule's cooldown elapses (`cooldown_minutes`
  or `default_cooldown_minutes`), then emits `still_triggered`; cooldown `0` never repeats.
  `dedupe[].next_repeat_at` shows when the next reminder is due.
- **triggered → ok** — emits one `resolved` alert.
- **sma_cross** — the condition is the crossing *bar*: `last_event_key` holds the bar time, so
  the same bar never alerts twice; a later bar with a new cross alerts again; there is no
  `resolved` notice.
- **unknown** (missing data) — state, `last_alert_at` and dedupe keys are left untouched;
  the rule appears in `skipped` and `dedupe[].state` is `unknown` for that run.

Quiet hours (`quiet_hours_start`, `quiet_hours_end` as `HH:MM`, in `timezone` — an IANA zone,
`UTC`, or `local`; crossing midnight works, e.g. `22:00`–`07:00`):

- A rule with `respect_quiet_hours: true` (default) that triggers during quiet hours is not
  alerted; its state becomes `pending` with `pending_since`. When quiet hours end, the held
  trigger is delivered once as `type: "triggered"`, `deferred: true`, and the text line is
  tagged `[TRIGGERED — held during quiet hours]`.
- A pending trigger that resolves before delivery is dropped (`suppressed` reason
  `pending_resolved`), because the alert was never sent.
- `still_triggered` reminders due during quiet hours wait (the timer is not reset) and fire
  after quiet hours.
- `resolved` notices falling due during quiet hours are suppressed (state still becomes ok).
- Rules with `respect_quiet_hours: false` alert normally during quiet hours.

## Data sources, delays and honest limits

| Asset class | Quote providers (in order) | History | Delay labels |
|---|---|---|---|
| Crypto | Coinbase Exchange `api.exchange.coinbase.com` → Kraken `api.kraken.com` (keyless) | Coinbase candles (300 recent bars; 1m/5m/15m/1h/6h/1d) → Kraken OHLC (720 bars; 1m/5m/15m/30m/1h/4h/1d/1w) | `realtime` |
| FX | Frankfurter `api.frankfurter.dev` → `api.frankfurter.app` → ECB daily reference XML `www.ecb.europa.eu` (keyless) | not supported | `eod` |
| US equities/ETFs | Finnhub → Twelve Data → FMP → Alpha Vantage (your keys) | Twelve Data (all intervals) → FMP daily resampled to weekly/monthly → Alpha Vantage compact daily (`1d`/`1w`/`1M` only) | Finnhub/Twelve Data `realtime`; FMP/Alpha Vantage `eod` |

- **Equity keys** (optional, free tiers): `EVA_FINANCE_FINNHUB_API_KEY` (60 calls/min),
  `EVA_FINANCE_TWELVE_DATA_API_KEY` (8 credits/min), `EVA_FINANCE_FMP_API_KEY` (250 requests/day),
  `EVA_FINANCE_ALPHA_VANTAGE_API_KEY` (25 requests/day). Add any to the profile's `.env`
  (`eva config set --prompt` or Eva's optional_env prompt on enable). Without a key, equity
  symbols produce a per-symbol error naming these env vars; crypto and FX still work. Keys
  are read through Eva secrets, sent only as that provider's query parameter, and never
  logged, returned or included in error text.
- **Delay honesty:** every quote and note says which provider answered and whether the data
  is `realtime`, `delayed` or `eod`, plus the provider timestamp; a quote whose own timestamp
  is older than its freshness window is flagged `stale` in the note. FX quotes are daily
  reference rates (published once per business day) — no intraday change, volume, bid/ask or
  history. The legacy `api.frankfurter.app` domain now answers with a 301 redirect to
  `api.frankfurter.dev`; Eva's HTTP service returns redirects without following them, so if
  the `.dev` request fails the chain falls through to the ECB daily XML (keyless, verified
  live).
- **Crypto day change:** Kraken's ticker carries today's opening price, so its quote gets
  `change`/`pct_change` directly. Coinbase's ticker has no previous close, so when a
  `pct_change_*` rule needs it, the day change is derived from the last two daily closes
  (note says `derived from coinbase daily closes`).
- **52-week range:** taken from the quote's own 52-week high/low when the provider publishes
  it (Twelve Data `fifty_two_week`, FMP `yearHigh`/`yearLow`). Otherwise it is computed from
  daily bars covering the lookback window (the newest bar is excluded so a partial today
  cannot hide a new high/low) and requires at least `lookback_days - 45` days of coverage.
  For crypto this prefers Kraken (720 daily bars); Coinbase's 300 daily bars cover ~300 days
  and a `high_52w`/`low_52w` rule is reported in `skipped` ("only 300 days available")
  instead of pretending 300 days is 52 weeks. Alpha Vantage's compact daily history (100
  bars) is likewise insufficient for 52-week rules.
- **Volume spike:** compares the latest daily bar's volume with the mean of the prior
  `avg_period` daily bars. While a bar is still forming (today for crypto/24h markets, the
  current session for equities) its volume is partial.
- **Insufficient data is never fabricated:** a rule that cannot be evaluated (missing quote
  field, fewer closes than the indicator needs, short 52-week coverage, FX history, no key)
  is listed in `skipped` with its reason and its state is left untouched.

## Settings

Set with `eva config set --force plugins.entries.market-alerts.settings.<key> <value>`.

| Setting | Default | Meaning |
|---|---|---|
| `default_cooldown_minutes` | 60 | Minimum gap before a still-triggered rule alerts again when the rule has no cooldown of its own (0-10080; 0 = alert only on trigger/resolve) |
| `quiet_hours_start` | `""` | Local start of quiet hours as `HH:MM` (e.g. `22:00`). Empty or equal to the end disables quiet hours |
| `quiet_hours_end` | `""` | Local end of quiet hours as `HH:MM` (e.g. `07:00`); may cross midnight |
| `timezone` | `UTC` | IANA zone (e.g. `Europe/London`), `UTC`, or `local` — used only for quiet hours |
| `quote_cache_minutes` | 1 | TTL for crypto/equity quotes reused by `alerts_check` (0-1440; 0 always refetches) |
| `fx_cache_minutes` | 360 | TTL for FX daily reference rates (0-10080) |
| `history_cache_minutes` | 360 | TTL for OHLCV history bars (0-10080; 0 always refetches) |
| `request_timeout_seconds` | 20 | Timeout per provider request (5-120) |
| `deliver` | `""` | Default `--deliver` target shown by `eva alerts schedule` (empty = Eva's default) |

Cache entries are keyed by symbol/interval/lookback bucket, never by URL or key. An expired
entry is never served after a failed refresh during `alerts_check`; the failure is reported
in `errors` and the rules for that symbol are skipped.

## CLI

```bash
eva alerts watch [list]                       # list watches with rule counts
eva alerts watch add BTC-USD --label Bitcoin  # auto-detects crypto/FX/equity
eva alerts watch remove BTC-USD | --id 1      # cascade-removes its rules
eva alerts rule [list] [--symbol BTC-USD] [--watch-id N]
eva alerts rule add --symbol BTC-USD --type price_above --threshold 100000 \
    [--label TEXT] [--cooldown-minutes N] [--ignore-quiet-hours] [--disable]
eva alerts rule update --id 1 --threshold 95000 [--enable|--disable] [--respect-quiet-hours]
eva alerts rule remove --id 1
eva alerts check [--text] [--symbol BTC-USD]
eva alerts history [--limit 20] [--symbol BTC-USD] [--hours 24] [--type triggered]
eva alerts schedule [--minutes 15] [--deliver telegram]
```

Rule flags: `--type`, `--threshold`, `--period`, `--interval`, `--fast`, `--slow`,
`--direction golden|death`, `--multiplier`, `--avg-period`, `--lookback-days`,
`--cooldown-minutes`, `--ignore-quiet-hours`, `--respect-quiet-hours`, `--enable`, `--disable`.

- `eva alerts check` exits 0 normally (including when nothing is due), 1 on bad usage or when
  every enabled rule failed because its symbols could not be fetched. `--text` prints only
  the ready-to-send text (or `Market alerts: no alerts.`), followed by any check errors.
- `eva alerts schedule` prints the recommended job (name `market-alerts-check`, schedule
  `<N>m`, prompt, deliver target) and the exact `eva cron create ... --no-wrap-response`
  command. It does not create the job itself.

## Storage and disclosure

- **Hosts contacted (HTTPS GET only, through `services.http.request` with Eva's
  HostPolicy):** `api.exchange.coinbase.com`, `api.kraken.com`,
  `api.frankfurter.dev`, `api.frankfurter.app`, `www.ecb.europa.eu`, and only when the
  matching `EVA_FINANCE_*` key is configured: `finnhub.io`, `api.twelvedata.com`,
  `financialmodelingprep.com`, `www.alphavantage.co`. `services.policy.check_fetch` is also
  asked before each request; there is no urllib fallback and no other network path.
- **What is sent:** only the requested symbols/pairs, intervals and dates; a configured API
  key travels as that provider's query parameter. No account identifiers, no telemetry.
- **Files:** one SQLite file, `market-alerts.sqlite3`, created under `services.data_dir`
  (path-checked with `services.policy.check_read`/`check_write`). It holds the response
  cache, watches, rules (with dedupe state) and the alert log. Nothing else is written.
- **No subprocesses, no telemetry, no self-updating, no background work beyond the cron job
  you schedule.** No wallet keys, no signing, no orders.
- **Delivery honesty:** `alerts_check` never pushes a notification. It logs emitted alerts
  and returns `text` with `delivery.pushed: false`; the text reaches a person only where the
  caller routes it — e.g. the Eva cron job from `eva alerts schedule`, whose prompt tells
  the agent to reply with the text, or `[SILENT]` when it is empty.
- Free tiers are personal-use; data may be delayed, end-of-day, unadjusted, rate-limited or
  changed without notice. **Nothing here is investment advice.**
- Platform note: pure Python stdlib (plus the Eva SDK) — works on NetBSD, FreeBSD/Linux and
  Adamantium.

## Tests

Offline suite (169 tests, no network; fixtures include trimmed live captures from Coinbase,
Kraken, Frankfurter, ECB, Finnhub, Twelve Data, FMP and Alpha Vantage plus clearly named
`synthetic_*` series for indicators):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/market-alerts/tests -q
```

Fixtures live in `tests/fixtures/`. `coinbase_ticker_btc_usd.json`, `coinbase_candles_btc_usd.json`,
`kraken_ticker_xbtusd.json`, `kraken_ohlc_xbtusd.json`, `frankfurter_latest_eur_usd.json`,
`ecb_daily.xml`, `finnhub_quote_aapl.json`, `twelvedata_quote_aapl.json`,
`twelvedata_time_series_aapl.json`, `fmp_quote_aapl.json`, `fmp_historical_aapl.json`,
`alphavantage_global_quote_ibm.json` and `alphavantage_time_series_daily_ibm.json` are
trimmed captures copied from the `markets` plugin's fixtures (same provider shapes).
`synthetic_coinbase_candles_rsi_low.json`, `synthetic_coinbase_candles_golden_cross.json`,
`synthetic_coinbase_candles_volume_spike.json`, `synthetic_coinbase_candles_52w_high.json`,
`synthetic_coinbase_candles_pct_change.json` and `synthetic_twelvedata_time_series_aapl.json`
are deterministic generated series (Coinbase/Twelve Data shapes) chosen so RSI, SMA cross,
volume spike and 52-week rules have known outcomes.
