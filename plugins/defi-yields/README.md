# DeFi Yields (Eva plugin)

Keyless DeFiLlama data for Eva: yield pools, protocol TVL and history, stablecoin pegs and
flows, plus a persistent watch list with deduped alert polling.

Wave 2 of the Eva finance suite — original MIT code by Akita Labs (no upstream project).

## Install

```bash
eva plugins install defi-yields
```

No API key and no account. Data comes from DeFiLlama's free public endpoints:
`yields.llama.fi` (pools — fetched in HTTP byte-range chunks because the payload is larger
than Eva's 10 MiB plugin response cap), `api.llama.fi` (protocols, protocol history) and
`stablecoins.llama.fi` (stablecoin supply, price, flows).

## Tools (`defi` toolset)

| Tool | What it does |
|---|---|
| `defi_yields` | Yield pools with filters: `chain`, `project`, `symbol`, `min_tvl`, `min_apy`, `max_apy`, `stablecoin_only`, `include_outliers`, `sort` (apy/tvl), `limit`; rows carry pool id, project, chain, symbol, TVL, APY (base + reward), stablecoin/IL flags, outlier flag and predictions |
| `defi_protocols` | Protocol TVL listing (sort/filter/limit) and one protocol's TVL history with chain breakdown |
| `defi_stablecoins` | Stablecoin listing (USD-pegged by default; `peg_type="all"` includes EUR and others) with price, peg deviation %, 1d/7d/30d supply flows and chain count |
| `defi_watch` | Add / list / update / remove watches: APY threshold bands on a pool (`min_apy`/`max_apy`) or a stablecoin depeg threshold (`max_deviation_pct`); each watch has a cooldown |
| `defi_poll` | Evaluate enabled watches against fresh data; reports only changed alerts (`triggered`/`resolved`) plus optional `still_triggered` reminders after the cooldown; `deliver_text=true` adds ready-to-send alert text; report errors per dataset instead of using stale data when a refresh fails |

CLI: `eva defi yields|tvl|stablecoins|watch|poll|schedule`.

## Scheduling

Pair `defi_poll` with an Eva cron job (the CLI `eva defi schedule` shows the recommended
job command, e.g. `eva cron add "*/15 * * * * eva defi poll --text"`). Polls are cheap:
results are cached in SQLite for 10–60 minutes depending on the dataset, and unchanged
conditions produce no alerts.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `pools_cache_minutes` | 10 | cache TTL for the yields pools payload (0 always refetches) |
| `protocols_cache_minutes` | 60 | cache TTL for protocol listings and TVL history |
| `stablecoins_cache_minutes` | 10 | cache TTL for the stablecoin listing |
| `alert_cooldown_minutes` | 360 | default cooldown between repeat alerts for a still-triggered watch |
| `repeat_alerts` | false | when true, a watch that remains triggered is reminded after its cooldown |
| `default_peg_threshold_pct` | 1.0 | default depeg threshold when a peg watch omits `max_deviation_pct` |

State lives in a single SQLite database, `defi-yields.sqlite3`, under the plugin data
directory: cached API responses, the watch list and alert state.

## Disclosure

- **Network:** GET/HEAD requests only to `yields.llama.fi`, `api.llama.fi` and
  `stablecoins.llama.fi` via Eva's HostPolicy-checked HTTP service; the yields `/pools`
  payload is downloaded with HTTP Range chunks and reassembled.
- **Files:** only `defi-yields.sqlite3` under the plugin data directory; paths go
  through the plugin read/write policy checks.
- **No wallets, keys or signing; no subprocesses, no telemetry, no background work**
  beyond the poll you schedule.
- DeFiLlama's free yields `/pools` endpoint is marked deprecated by DeFiLlama and data may
  be delayed, incomplete or rate-limited. Stablecoin peg deviation is only evaluated for
  `peggedUSD` assets with a price quote. **Not financial advice.**

## Tests

Offline suite (trimmed real DeFiLlama fixtures):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/c4b83665aad36203/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/defi-yields/tests -q
```

## Platform notes

Pure Python stdlib (plus the Eva SDK). Works on NetBSD, FreeBSD, Linux and Adamantium.
