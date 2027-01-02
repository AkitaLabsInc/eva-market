# Housing Desk

U.S. HUD Fair Market Rents (FMRs) and Income Limits for states, metro areas and counties,
wrapped as an Eva plugin with model tools and the `eva housing` CLI.

- **Plugin id:** `housing-desk`
- **Toolset:** `housing-desk` — `housing_status`, `housing_fmr`, `housing_income_limits`, `housing_search`
- **CLI:** `eva housing status|fmr|income-limits|search`
- **Source:** HUD USER API, `https://www.huduser.gov/hudapi/public`
  ([docs](https://www.huduser.gov/portal/dataset/fmr-api.html))
- **Auth:** HUD USER access token via `Authorization: Bearer <token>`
- **Verified live:** 2027-01-02 (keyless auth behavior; keyed success shapes are docs-only —
  see [Verification](#verification-2027-01-02))

## Install

```bash
eva plugins install housing-desk --enable
# or validate/enable a local checkout:
eva plugins doctor /path/to/housing-desk
```

Create a free HUD USER account, select the Datasets API, and create an access token at
<https://www.huduser.gov/hudapi/public/login>. Then configure it as a plugin setting or in
the profile `.env`:

```bash
eva config set --force plugins.entries.housing-desk.settings.hud_api_token "<token>"
# or add HUD_API_TOKEN=<token> to $HERMES_HOME/.env (declared in optional_env)
```

Resolution order: non-empty `hud_api_token` plugin setting → `HUD_API_TOKEN` environment
variable → profile secret `HUD_API_TOKEN`. The token is never returned by tools, logged, or
included in results/errors; error text redacts it.

Without a token, `housing_fmr`, `housing_income_limits` and `housing_search` with a `state`
return a `ToolError` with `details.reason = "missing_key"`. `housing_status` and
`housing_search` without a state work offline.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `housing_status` | none | Source, endpoints, `key_configured`/`key_source`, limits, live-verification notes, caveats. No network. |
| `housing_fmr` | `state` (required, 2-letter code, e.g. `CA`), `year?` (int, e.g. `2026`) | State FMRs normalized to areas with `rents: {br0..br4}`. |
| `housing_income_limits` | `state` (required, 2-letter code), `year?` (int) | State income limits normalized to `median_family_income` and `limits` by household size `1`-`8`. |
| `housing_search` | `state?`, `query?`, `year?`, `limit?` (1-200, default 100) | Without `state`: built-in HUD state/territory list (no network). With `state`: that state's FMR areas filtered by `query` (all words, case-insensitive, matched against area code/name/county/town/metro/state name). |

All data calls are HTTPS GETs to `www.huduser.gov` only, with a 20 s default timeout
(`timeout_seconds`, 1-60) and a 16 MiB response cap. Tool handlers return `ToolError` rather
than raising; `details.reason` is one of `missing_key`, `invalid_state`, `invalid_year`,
`invalid_limit`, `invalid_query`, `unauthorized`, `forbidden`, `not_found`,
`invalid_request`, `rate_limited`, `http_error`, `network_error`, `response_too_large`,
`invalid_response`, `invalid_url`, or `internal`.

### `housing_fmr` response

```json
{
  "ok": true,
  "service": "fmr",
  "state": "MA",
  "state_name": "Massachusetts",
  "year": "2026",
  "count": 2,
  "counts": {"metroareas": 1, "counties": 1},
  "areas": [
    {
      "area_type": "metro",
      "code": "METRO12700M12700",
      "name": "Barnstable Town, MA MSA",
      "county_name": null,
      "town_name": null,
      "metro_name": null,
      "state": "MA",
      "state_name": "Massachusetts",
      "small_area": false,
      "fmr_percentile": null,
      "rents": {"br0": 925, "br1": 1048, "br2": 1394, "br3": 1757, "br4": 1919}
    }
  ],
  "source": "HUD USER Fair Market Rents API (fmr/statedata)",
  "source_url": "https://www.huduser.gov/hudapi/public/fmr/statedata/MA",
  "caveats": ["…"],
  "notes": []
}
```

`br0` is HUD's `Efficiency` (studio) FMR; `br1`..`br4` are `One-Bedroom`..`Four-Bedroom`.
HUD returns rents as strings or numbers; the plugin normalizes them to ints/floats (or
`null` when absent). County rows may include `county_name`, `town_name` (New England towns),
`metro_name`, and `fmr_percentile`; `small_area` reflects HUD's `smallarea_status` when
present.

### `housing_income_limits` response

```json
{
  "ok": true,
  "service": "income_limits",
  "state": "AL",
  "year": "2026",
  "household_sizes": [1, 2, 3, 4, 5, 6, 7, 8],
  "count": 1,
  "areas": [
    {
      "area_type": "state",
      "code": "01",
      "name": "Alabama",
      "county_name": null,
      "town_name": null,
      "metro_name": null,
      "state": "AL",
      "state_name": "Alabama",
      "median_family_income": 65900,
      "limits": {
        "extremely_low_30": {"1": 13850, "2": 16910, "3": 21330, "4": 25750, "5": 30170, "6": 34590, "7": 39010, "8": 43430},
        "very_low_50": {"1": 23100, "2": 26400, "3": 29700, "4": 32950, "5": 35600, "6": 38250, "7": 40900, "8": 43500},
        "low_80": {"1": 36900, "2": 42200, "3": 47450, "4": 52700, "5": 56950, "6": 61150, "7": 65350, "8": 69600}
      }
    }
  ],
  "source": "HUD USER Income Limits API (il/statedata)",
  "source_url": "https://www.huduser.gov/hudapi/public/il/statedata/AL",
  "caveats": ["…"],
  "notes": []
}
```

HUD's source field `median_income` is normalized to `median_family_income` (area Median
Family Income, not median household income). Limits are read defensively from HUD's
`very_low`/`extremely_low`/`low` maps with `il50_pN`/`il30_pN`/`il80_pN` keys, from flat
`il*_pN` fields, and from `VeryLow`/`ExtVeryLow`/`Low` maps with `l1`..`l8` keys. Missing
values become `null`; the full 1-8 size map is always present for each tier.

### `housing_search` response

Without `state`:

```json
{
  "ok": true, "service": "search", "mode": "states", "query": null,
  "count": 56, "returned": 56, "truncated": false, "limit": 100,
  "states": [{"code": "AL", "name": "Alabama"}, "…"],
  "source": "Built-in HUD USER state/territory list",
  "source_url": "https://www.huduser.gov/hudapi/public/fmr/listStates",
  "caveats": ["…"], "notes": ["…"]
}
```

With `state`, it calls the same `fmr/statedata` endpoint as `housing_fmr` and returns
`mode: "areas"`, `state`, `year`, `query`, `count` (all matches), `returned` (after `limit`),
`truncated`, `limit`, `areas` (same shape as `housing_fmr.areas`), `source`, `source_url`,
`caveats`, `notes`.

## CLI

```bash
eva housing status [--json]
eva housing fmr CA [--year 2026] [--limit 20] [--json]
eva housing income-limits CA [--year 2026] [--limit 20] [--json]
eva housing search [--state CA] [--query "Los Angeles"] [--year 2026] [--limit 100] [--json]
```

The CLI root is `eva housing` (no core or installed-plugin conflict was found on 2027-01-02;
the fallback would have been `housing-desk`). Errors return status 1 with `✗ …`.

## Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| `hud_api_token` | secret (`HUD_API_TOKEN`) | `""` | HUD USER access token. Sent as `Authorization: Bearer <token>`; required for data calls. |
| `timeout_seconds` | int | `20` | Per-request HTTP timeout, clamped 1-60. |

## Data sources, limits and caveats

- **HUD USER FMR API:** `GET https://www.huduser.gov/hudapi/public/fmr/statedata/{statecode}?year=`
  (base `/hudapi/public/fmr`). `year` is optional; omit for HUD's latest. HUD's documented
  response is `{"data": {"year": "...", "metroareas": [...], "counties": [...]}}`; area rows
  carry `Efficiency`, `One-Bedroom`, `Two-Bedroom`, `Three-Bedroom`, `Four-Bedroom` (strings or
  numbers), plus codes/names and `smallarea_status`/`FMR Percentile`.
- **HUD USER Income Limits API:** `GET https://www.huduser.gov/hudapi/public/il/statedata/{statecode}?year=`.
  Official docs show the per-entity `il/data/{entityid}` shape
  (`{"data": {"year", "median_income", "very_low": {"il50_p1".."il50_p8"}, "extremely_low":
  {"il30_p1".."il30_p8"}, "low": {"il80_p1".."il80_p8"}}}`) and list `il/statedata` as the
  state endpoint; the parser accepts both that flat state-summary shape and metroareas/counties
  arrays with `VeryLow`/`ExtVeryLow`/`Low` (`l1`..`l8`) maps.
- **Rate limits:** HUD responses on 2027-01-02 showed `x-ratelimit-limit: 60`; keep calls
  modest and cache results for high-volume use.
- **FMR caveats:** FMRs are gross-rent estimates (rent plus utility allowance) used for
  payment standards such as Section 8 vouchers — not market listings. Most are 40th-percentile
  rents (some areas 50th; Small Area FMRs can vary by ZIP). Metro and county rows overlap;
  check the returned year and HUD's official tables before decisions.
- **Income limit caveats:** these are HUD program eligibility ceilings (30%/50%/80% of Area
  Median Family Income by household size), not general affordability standards. Actual
  eligibility depends on program/agency rules (income exclusions, assets, utility allowances,
  preferences). Other HUD programs (HOME, HTF, MTSP, HERA special, CDBG) publish different
  tables not returned here. State-level values may aggregate HUD areas.
- HUD data is a public-domain U.S. Government dataset; this plugin is not endorsed by HUD.

### Disclosure

- **Network:** read-only HTTPS GETs only to `www.huduser.gov` (fixed host allowlist, path under
  `/hudapi/public/`). No other network targets.
- **Secrets:** `hud_api_token` / `HUD_API_TOKEN` is sent only as the `Authorization: Bearer`
  header to `www.huduser.gov`; it is not written to disk, logged, returned in tool output, or
  included in `source_url` (HUD puts the token in the header, not the URL), and is redacted
  from error text.
- **Filesystem / processes:** no files written, no subprocesses, no telemetry.

## Verification (2027-01-02)

- **Docs — verified live:** `GET https://www.huduser.gov/portal/dataset/fmr-api.html` returned
  HTTP 200 (217,850 bytes after an initial HTTP 202 empty response) and documents the base URL,
  endpoints (`fmr/listStates`, `fmr/statedata/{statecode}`, `il/statedata/{statecode}`,
  `il/data/{entityid}`), the optional `year` parameter, `Authorization: Bearer` auth, key signup
  steps, and response codes 200/400/401/403/404/405/406/500 plus `fmr/statedata` and `il/data`
  response examples.
- **Keyless auth errors — verified live:** `GET
  https://www.huduser.gov/hudapi/public/fmr/statedata/CA?year=2026` returned HTTP 401
  `content-type: application/json`, body `{"error":"Unauthenticated"}`,
  `x-ratelimit-limit: 60`. `GET /hudapi/public/il/statedata/CA` returned the same HTTP 401
  body. Requests with `Authorization: Bearer`, `Bearer INVALID_TOKEN_123` and `Basic abc` all
  returned the same 401 body — invalid and missing tokens are not distinguished.
- **Keyed success — documented only:** no HUD token was configured on the test host, so
  authenticated success responses were **not** live-verified. The normalizers follow the
  documented shapes above (and tolerate the flat/array alternatives for `il/statedata`, whose
  separate response example is not printed on the docs page).
- **Key signup URL:** <https://www.huduser.gov/hudapi/public/login> (the docs link to
  `/hudapi/public/login` and `/hudapi/public/register?comingfrom=2,3`).

## Tests

From the Eva checkout (offline; no network, no real token):

```bash
cd /srv/eva-agent
timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/housing-desk/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`) plus `hermes_sdk`/`pydantic`; no compiled
dependencies or platform-specific code. Works on NetBSD, FreeBSD, Linux, macOS and Windows
wherever Eva runs.
