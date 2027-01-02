# Border Waits

Official border wait times for Eva, keyless — a first-party plugin in the
`AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `border`): `border_crossings`, `border_waits`, `border_summary`
- **CLI**: `eva border-waits crossings | waits DIRECTION CROSSING | summary`
- **Feeds**: US CBP Border Wait Times (`bwt.cbp.gov`) and CBSA Border Wait Times
  (`www.cbsa-asfc.gc.ca`) — public, keyless, no account
- **Requires**: Eva `>=1.1.0`; standard library only (no third-party packages)

## Install

From the catalog (once published) or a local checkout:

```bash
eva plugins install border-waits --enable
# or, from a clone of eva-market:
eva plugins install file:///abs/path/eva-market --ref <sha> --enable
```

## What it does

| Direction | Feed | Covers |
|---|---|---|
| `into-us` | US CBP (`GET https://bwt.cbp.gov/api/waittimes`) | Entering the United States at US land ports of entry on the **Canadian** and **Mexican** borders. Passenger, commercial and pedestrian lane groups. |
| `into-canada` | CBSA (`GET https://www.cbsa-asfc.gc.ca/bwt-taf/bwt-eng.csv`) | Entering Canada at Canadian border crossings. Travellers and commercial flows only — the feed has **no pedestrian** data. |

CBP reports each port as a **lane group** with `standard_lanes`, plus `NEXUS_SENTRI_lanes` /
`ready_lanes` for passengers, `FAST_lanes` for commercial and `ready_lanes` for pedestrians;
every lane carries `operational_status`, `delay_minutes`, `lanes_open` and `update_time`.
CBSA reports one wait per flow per office (`Travellers Flow - Canada bound`,
`Commercial Flow - Canada bound`) as text (`No Delay`, `5 minutes`, `1 hour 10 minutes`,
`Not Applicable`, `--`). The CBSA U.S.-bound columns are parsed but not exposed: in the live
feed they are `--` for every office.

## Tools

### `border_crossings`

List crossings from either feed, optionally filtered and name-ranked.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `direction` | `into-us` \| `into-canada` \| `both` | `both` | Which feed(s) to list |
| `border` | `canada` \| `mexico` \| `all` | `all` | Filter on the CBP feed only; CBSA offices are always Canadian |
| `query` | string \| null | `null` | Name filter (port, bridge, city, CBSA location); results ranked by match strength, weak also-rans dropped |
| `limit` | int 1–500 | `200` | Maximum rows |
| `refresh` | bool | `false` | Bypass the cache and fetch live |

Returns `{count, total, crossings, sources}`. Each crossing:
`{id, direction, source, border, port, crossing, name, location, hours, port_status, vehicles,
updated_text, updated_utc}`. `hours`, `port_status`, `location` are `null` where the feed does
not publish them (CBSA). `updated_utc` is `null` unless the feed printed a zone abbreviation.
`sources` carries per-direction cache metadata `{source, cached, stale, fetched_at,
cache_age_seconds, error?}`.

### `border_waits`

Wait time for one named crossing, vehicle group and lane.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `direction` | `into-us` \| `into-canada` | required | Feed to read |
| `crossing` | string | required | Bridge, port, customs-office or city name |
| `vehicle` | `passenger` \| `commercial` \| `pedestrian` | `passenger` | Lane group |
| `lane` | `standard` \| `nexus` \| `fast` \| `ready` \| `all` | `standard` | CBP lane type; `all` returns every lane of the group with the standard lane at the top level when present. CBSA only supports `standard`/`all` |
| `refresh` | bool | `false` | Bypass the cache and fetch live |

Returns:

```
{direction, source, source_label, id, name, port, crossing, border, location,
 vehicle, lane, status, raw_status, delay_minutes, delay_text,
 lanes_open, maximum_lanes, update_time,
 port_status, hours, updated_text, updated_local, updated_utc,
 lanes: [{lane, status, delay_minutes, delay_text, lanes_open, maximum_lanes, update_time}],
 fetched_at, cache_age_seconds, stale, cache_error?}
```

`status` is one of:

- `no_delay` — the feed says no delay; `delay_minutes` is the published number (0, or a small
  non-zero value when CBP reports e.g. `no delay` with `4` minutes)
- `delay` — see `delay_minutes` / `delay_text`
- `closed` — lanes closed
- `not_applicable` — the feed marks the lane N/A
- `no_data` — CBP `Update Pending`, or CBSA `--` / blank

`delay_minutes` is `null` unless a number was published. `updated_local` is the agency's local
port time; `updated_utc` is derived from its zone abbreviation (e.g. `EST`, `PST`, `AST`) and
is `null` when none is printed. `delay_text` is always human-readable.

### `border_summary`

Aggregate counts and delay bands per direction.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `direction` | `into-us` \| `into-canada` \| `both` | `both` | Directions to summarize |
| `border` | `canada` \| `mexico` \| `all` | `all` | CBP border filter |
| `vehicle` | `passenger` \| `commercial` \| `pedestrian` | `passenger` | Lane group |
| `lane` | `standard` \| `nexus` \| `fast` \| `ready` | `standard` | One lane type |
| `top` | int 1–20 | `5` | Worst crossings listed per direction |
| `refresh` | bool | `false` | Bypass the cache and fetch live |

Each direction's section returns `{source, source_label, crossings, with_lane, reporting,
no_delay, delayed, closed, not_applicable, no_data, bands, average_delay_minutes,
max_delay_minutes, worst, updated_utc, fetched_at, cache_age_seconds, stale, cache_error?}`.

Bands use fixed thresholds (`thresholds: {minor: 15, moderate: 30, major: 60}`):
`0` = no delay band, `1–14` minor, `15–29` moderate, `30–59` major, `60+` severe. Bands are
computed from the published `delay_minutes` for every numeric reading — including a CBP
`no delay` status that still carries a non-zero minute count (e.g. 4 min lands in `minor`).
For `into-us` with `border=all`, `by_border` holds `{canada|mexico: {crossings, with_lane,
reporting, average_delay_minutes, max_delay_minutes}}`.

## CLI

```bash
eva border-waits                                      # usage
eva border-waits crossings [--direction both] [--border all] [--query TEXT] [--limit 200] [--refresh] [--json]
eva border-waits waits into-us "Peace Bridge" [--vehicle passenger] [--lane standard] [--refresh] [--json]
eva border-waits waits into-canada "Ambassador Bridge" --vehicle commercial
eva border-waits summary [--direction both] [--border all] [--vehicle passenger] [--lane standard] [--top 5] [--json]
```

Text output is a compact table or key/value block; `--json` prints the same objects the tools
return. Errors exit 1 with an `Error: …` line.

## Name matching

`border_waits` resolves names deterministically instead of guessing:

- Every crossing is scored against its crossing name (`Blaine — Pacific Highway`), its
  `port + crossing` form, the port alone (`Blaine`) and any CBSA location part
  (`Fort Erie`, `Buffalo` from `Fort Erie, ON/Buffalo, NY`). Accents, punctuation, `&`,
  `St.`/`Saint`, and missing spaces (`Peacebridge`) are normalised.
- A clear winner is returned. A **near tie** (within 4 points) returns an `ambiguous` error
  listing the candidates — e.g. `Blaine`, `Buffalo`, `Detroit`, `Lacolle` each name several
  crossings.
- CBP names the **US port**, CBSA names the **Canadian office**, so the same physical bridge
  can have two names: `Peace Bridge` is `Buffalo/Niagara Falls — Peace Bridge` in CBP and
  `Peace Bridge` in CBSA; `Champlain` (CBP) is `St-Bernard-de-Lacolle` (CBSA) for the same
  corridor. CBP reports `Blaine`'s three crossings (`Pacific Highway`, `Peace Arch`,
  `Point Roberts`) separately — name the bridge.
- Errors: `not_found` (with closest known names), `ambiguous` (with candidates), `no_lane`
  (no such lane for that vehicle), `unsupported_vehicle` / `unsupported_lane` (CBSA
  pedestrian or lane breakdown), `invalid_arguments`, `fetch_failed`.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `cache_ttl_seconds` | `120` | Seconds a parsed feed is kept in profile state (0–86400; `0` disables caching). |
| `request_timeout_seconds` | `15` | Per-request HTTP timeout (1–120). |

```bash
eva config set --force plugins.entries.border-waits.settings.cache_ttl_seconds 60
```

## Data sources and disclosure

- **Read-only GET** to two hosts only: `https://bwt.cbp.gov/api/waittimes` (US CBP) and
  `https://www.cbsa-asfc.gc.ca/bwt-taf/bwt-eng.csv` (CBSA). Requests go through Eva's
  `services.http` (profile network policy); when no SDK services object is present, a stdlib
  `urllib` fallback applies the same public-address guard (https only, standard port, public
  resolved addresses) and follows up to two redirects only within the same host.
- **No keys, accounts or credentials** are needed, requested, stored or sent. Request headers
  are a User-Agent and Accept only; no personal data is transmitted.
- **Cache**: parsed crossings are cached in the profile's plugin state under `feed.cache.cbp` /
  `feed.cache.cbsa` for `cache_ttl_seconds`. A failed refresh serves the cached list labelled
  `stale: true` with `cache_error`; with no cache it is a `fetch_failed` error.
- **No subprocesses, no telemetry, no background jobs, no self-updating**, and nothing is
  written outside plugin state.
- **Accuracy limits**: values are exactly as published by CBP/CBSA. Feeds update on the
  agencies' own schedule and can lag, print `Update Pending` / `--`, or omit lanes. Timestamps
  are the agencies' local port times; a UTC instant is derived only from a published zone
  abbreviation and is otherwise `null`. Wait times are informational, not a guarantee.

## Tests

The suite is fully offline: hand-built fixtures shaped like the documented feeds
(`tests/fixtures/README.md`) plus a `FakeHttp` stub — no network, no subprocesses.

```bash
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" \
  python -m pytest /srv/eva-market/plugins/border-waits/tests -q
```

Coverage: CBP/CBSA parsing (statuses, delay strings, timestamps, BOM + doubled columns,
trailing-space/empty names), the transport (SDK path, retry/429, redirect guard, body cap,
public-address guard), cache behaviour (hit/TTL/refresh/stale fallback/errors), name matching
(ambiguity, normalisation, no-lane), summaries, every tool through `TestHost`, and the CLI.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS, Windows, FreeBSD,
NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Troubleshooting: CBSA `ConnectTimeout` while CBP works

Some networks get **no SYN reply at all** from Shared Services Canada's range
(198.103.0.0/16) — packets vanish mid-route on both 443 and 80, while CBP and Akamai-fronted
`canada.ca` answer instantly. That is a blackholed range, not a plugin timeout/TLS/DNS issue:
raising `request_timeout_seconds` alone cannot fix it (no SYN-ACK ever arrives).

Confirm with a bare TCP connect test to the resolved CBSA IP vs a known-good host, then route
around it: set `socks_proxy` to a local SOCKS5 listener (e.g. the Tor plugin:
`eva tor start`, then `eva config set --force plugins.entries.border-waits.settings.socks_proxy 127.0.0.1:9050`).
The transport retries network errors once and floors each proxied operation at 60 s (cold
Tor→CBSA TLS took ~52 s once, then seconds). Live-verified: Peace Bridge into-Canada returns
2 minutes through the proxy while direct connects time out.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object, tool declarations, CLI commands |
| `tools.py` | `ToolParams` models and tool handlers |
| `service.py` | Feed cache, name matching, waits/summary logic, `BorderError` |
| `sources.py` | Feed URLs, CBP/CBSA parsers, delay text, timestamps |
| `transport.py` | `services.http` GET first, guarded `urllib` fallback |
| `cli.py` | `eva border-waits …` formatting |
