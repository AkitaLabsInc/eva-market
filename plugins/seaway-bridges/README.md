# Seaway Bridges

Official St. Lawrence Seaway bridge status for Eva — a first-party plugin in the
`AkitaLabsInc/eva-market` monorepo. The St. Lawrence Seaway Management Corporation publishes
bridge status on HTML pages only (no JSON API); this plugin reads those five regional pages,
normalises the published status wording and planned closure notices, and caches the parsed
result briefly.

- **Tools** (toolset `bridges`): `bridges_status`, `bridges_closures`, `bridge_lookup`
- **CLI**: `eva seaway-bridges status | closures | lookup QUERY`
- **Sources**: five official pages on `seaway-greatlakes.com` — public, keyless, no account
- **Requires**: Eva `>=1.1.0`; standard library only (no third-party packages)

## Install

From the catalog (once published) or a local checkout:

```bash
eva plugins install seaway-bridges --enable
# or, from a clone of eva-market:
eva plugins install file:///abs/path/eva-market --ref <sha> --enable
```

## Groups

| Group id | Page label | Source URL |
|---|---|---|
| `st-catharines-thorold` | St. Catharines / Thorold | `https://seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgeSCT` |
| `port-colborne` | Port Colborne (page title "Colborne") | `https://seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgePC` |
| `salaberry-beauharnois-suroit` | Salaberry / Beauharnois / Suroît | `https://seaway-greatlakes.com/bridgestatus/detailsmai2?key=BridgeSBS` |
| `montreal-south-shore` | Montreal South Shore | `https://seaway-greatlakes.com/bridgestatus/detailsmai?key=BridgeM` |
| `kahnawake` | Kahnawake | `https://seaway-greatlakes.com/bridgestatus/detailsmai?key=BridgeK` |

Short aliases are accepted wherever a group is a free string (CLI, service API): `sct`, `pc`,
`sbs`, `m`, `k`. The tool schemas use the canonical ids (plus `all`). `resolve_group`
additionally accepts labels and the site's page keys (`BridgeSCT`, `BridgePC`, `BridgeSBS`,
`BridgeM`, `BridgeK`) and ignores case, accents and punctuation.

Two HTML layouts are parsed:

- **table layout** (`detailsnai`, `detailsmai`) — each bridge is a `table#grey_box` with a
  `span.lgtextblack` name, `span#status` status, `img` colour (`green.gif` / `yellow.gif` /
  `red.gif`) and an optional `span.lgtextblack10` "Next Arrival: HH:MM" line.
- **card layout** (`detailsmai2`, Salaberry / Beauharnois / Suroît) — each bridge is a
  `div.bridge-item` with an `h3` name, `h1.status-title` status and `p.item-data` lift
  forecasts.

## Tools

### `bridges_status`

Current statuses and closure notices for all groups or one group.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `group` | `all` \| canonical group id | `all` | Which page(s) to read |
| `refresh` | bool | `false` | Bypass the cache and fetch now |

Returns:

```
{generated_at, group, complete, bridge_count, closure_count,
 counts: {available, raising_soon, unavailable, unknown},
 bridges: [...], closures: [...], groups: {<group id>: {...}}, errors?: [...]}
```

Each bridge is:

```
{id, group, group_label, name, status, signal, state, available, raising_soon,
 raised_since, next_arrival, lift_forecast}
```

- `status` — the site's own wording (`"Available"`, `"Available (raising soon)"`,
  `"Unavailable (raised since 17:40)"`), or `null` when the page omitted it.
- `state` — normalised to `available`, `raising_soon`, `unavailable` or `unknown`.
  Precedence: text containing `unavailable` or `closed` → `unavailable`; `raising soon` →
  `raising_soon`; `available` → `available`; otherwise the colour signal decides
  (`green` → available, `yellow` → raising_soon, `red` → unavailable); otherwise `unknown`.
- `available` — `true` only for `available` / `raising_soon`; `unknown` is never reported as
  available.
- `raising_soon` — `true` for `Available (raising soon)` (the site's yellow state).
- `raised_since` — the `HH:MM` from `"raised since HH:MM"` when published, else `null`.
- `next_arrival` — the `HH:MM` from the legacy `"Next Arrival"` line; `null` for `----` or
  when absent.
- `lift_forecast` — the card-layout forecast text (e.g. `"No anticipated bridge lifts"`, or
  multiple `p.item-data` items joined with `"; "`); `null` when absent.
- `signal` — `green`, `yellow`, `red` or `null` (the page's colour cue).
- `id` — `"<group>:<slug>"`, e.g. `st-catharines-thorold:lakeshore-rd-bridge-1`.

Each closure in `closures` is
`{id, closure_id, group, group_label, bridge, text, url}`: `text` is the notice as published,
`bridge` is the name parsed from the `"<name> Closure. …"` pattern (else `null`) and `url`
is the `…/bridgestatus/detailsclosure/<id>` link when the notice has one on
`seaway-greatlakes.com` (else `null`). Detail pages are **not** fetched.

Each entry in `groups` is
`{group, label, url, ok, cached, stale, fetched_at, cache_age_seconds, bridge_count,
closure_count, error?}`. `cached: true` means the short cache was used; `stale: true` means
the refresh failed and the cached page is shown with `error` explaining why; `ok: false`
means the group could not be loaded and has no cached page (only possible with `group='all'`,
where the other groups are still returned, `complete` is `false`, and `errors` lists
`{group, label, reason, message}`). If every requested page fails, the tool returns a
`fetch_failed` error instead of data.

### `bridges_closures`

Planned bridge-closure notices published on the pages.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `group` | `all` \| canonical group id | `all` | Which page(s) to read |
| `refresh` | bool | `false` | Bypass the cache and fetch now |

Returns `{generated_at, group, complete, count, closures, groups, errors?}` — shapes as above.
`count` is the number of notices in `closures`. These are only the planned closures the site
chooses to post; emergency, weather or last-minute lifts may not appear here.

### `bridge_lookup`

Find bridges by a name substring.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string | required | Substring of a bridge name |
| `group` | `all` \| canonical group id | `all` | Limit the search to one group |
| `refresh` | bool | `false` | Bypass the cache and fetch now |

Returns `{generated_at, query, group, complete, count, matches, groups, errors?}` where
`matches` are full bridge records (same shape as `bridges_status`). Matching folds case,
accents and punctuation, so `recreo` matches `Sainte-Catherine/RécréoParc Bridge`,
`bridge 4` matches `Queenston St. (Bridge 4)` and `19a` matches `Mellanby Ave. (Bridge 19A)`.
Results are ranked exact name first, then prefix, then word-boundary, then substring, with
group order and name breaking ties. No match is `count: 0, matches: []` (not an error); a
blank or punctuation-only query is an `invalid_arguments` error.

## CLI

```bash
eva seaway-bridges                                                 # usage
eva seaway-bridges status [--group GROUP] [--refresh] [--json]
eva seaway-bridges closures [--group GROUP] [--refresh] [--json]
eva seaway-bridges lookup QUERY [--group GROUP] [--refresh] [--json]
```

`--group` accepts `all`, any canonical group id, and the short aliases `sct`, `pc`, `sbs`,
`m`, `k`. Text output is a compact per-group listing; `--json` prints exactly the objects the
tools return. Errors exit 1 with an `Error: …` line.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `cache_ttl_seconds` | `45` | Seconds a parsed page is kept in profile state (0–3600; `0` disables caching). |
| `request_timeout_seconds` | `15` | Per-request HTTP timeout (1–120). |

```bash
eva config set --force plugins.entries.seaway-bridges.settings.cache_ttl_seconds 60
```

## Data sources and disclosure

- **Read-only GET** to `seaway-greatlakes.com` only (the five URLs in the table above; a
  redirect to `www.seaway-greatlakes.com` is also allow-listed). Requests go through Eva's
  `services.http` (profile network policy); when no SDK services object is present, a stdlib
  `urllib` fallback applies the same public-address guard (https only, standard port, public
  resolved addresses). A once-per-attempt retry on 429/502/503/504, at most two https
  redirects on allow-listed hosts, and a 4 MiB body cap apply.
- **HTML scraping, not an API.** The pages are parsed with Python's stdlib `HTMLParser`; no
  browser, JavaScript execution or third-party dependency is involved. The Google Analytics
  script references in the captured pages are ignored and never fetched.
- **No keys, accounts or credentials** are needed, requested, stored or sent. Request headers
  are a User-Agent (`EvaSeawayBridges/0.1 (+https://github.com/AkitaLabsInc/eva-market)`) and
  Accept only; no personal data is transmitted.
- **Cache**: each parsed page is cached separately in the profile's plugin state under
  `page.cache.<group>` for `cache_ttl_seconds` (default 45 s). A failed refresh (HTTP error,
  network error, or page whose markup yields no bridges) serves the cached page labelled
  `stale: true` with `error` explaining why; with no cache it is a `fetch_failed` error.
- **No subprocesses, no telemetry, no background jobs, no self-updating**, and nothing is
  written outside plugin state.

### Honest scraping caveats

- **Markup can change.** The site is HTML with two different layouts today; a redesign can
  break parsing. When a page yields zero bridge entries the plugin reports a `fetch_failed`
  error saying the markup may have changed — it never returns an empty "all clear" result.
- **No server timestamp.** Each page says "Last refreshed at:" but that value is filled in by
  client-side JavaScript (`sysTime()`), i.e. the visitor's browser clock. The plugin does not
  parse it; quote `fetched_at` (when Eva retrieved the page) instead. Pages also carry
  `<meta http-equiv="refresh" content="120">`, so the site itself refreshes the view every
  120 s.
- **Statuses are quoted, not judged.** The wording, colour and closure text are exactly what
  SLSMC publishes. The colour signal is only used when the status text is missing or
  unrecognised. A bridge with neither is `unknown`, never assumed available.
- **"Next Arrival" and lift forecasts are predictions.** They are SLSMC's own estimates for
  the next 60 minutes (or 15-minute colour window) and can change with wind, current and
  marine traffic; the site's FAQ says as much.
- **Closure notices are only what is posted.** The plugin reads the closure blocks and their
  `detailsclosure/<id>` links; it does not fetch the detail pages, and unposted or emergency
  closures will not appear. The new-layout page only shows an outage section when one exists.
- **Informational only.** Bridge availability changes constantly; this is not a guarantee and
  must not be relied on for emergency, safety, navigation or legal decisions.

## Tests

The suite is fully offline: saved HTML captures of all five official pages
(`tests/fixtures/`, captured 2027-01-01 — see `tests/fixtures/README.md`) plus a `FakeHttp`
stub — no network, no subprocesses.

```bash
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" \
  python -m pytest /srv/eva-market/plugins/seaway-bridges/tests -q
```

125 tests cover both layouts against the saved captures, status normalisation (including the
colour fallback and `unknown`), next-arrival parsing, closure parsing (linked, unlinked,
external-link, duplicate), parse failures, group aliases, cache hit/expiry/refresh/stale
fallback, partial and total group failures, lookup ranking and group filtering, the
transport (SDK path, retry/429, redirect allow-list, body cap, public-address guard), every
tool through `TestHost`, and the CLI.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS, Windows, FreeBSD,
NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object, tool declarations, CLI commands |
| `tools.py` | `ToolParams` models and tool handlers |
| `service.py` | Per-group page cache, aggregation, stale fallback, lookup |
| `sources.py` | Group catalogue, HTML parser for both layouts, status normalisation |
| `transport.py` | `services.http` GET first, guarded `urllib` fallback |
| `cli.py` | `eva seaway-bridges …` formatting |
