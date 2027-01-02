# fuel-desk

Eva plugin `fuel-desk` — U.S. weekly retail gasoline and diesel prices from the
U.S. Energy Information Administration (EIA) API v2, dataset `petroleum/pri/gnd`
(Weekly Retail Gasoline and Diesel Prices). Three tools on the `fuel-desk` toolset
and `eva fuel status|prices|regions`.

- **Version:** 0.1.0 · **Author:** Akita Labs · **Licence:** MIT
- **Network:** HTTPS GET only to `api.eia.gov` (stdlib `urllib`)
- **Key:** EIA API v2 key required (`api_key` query parameter)
- **Local files / cache / telemetry / subprocesses:** none

## Install

Install from the Eva Market catalog entry (when published) or copy the plugin
directory into `$HERMES_HOME/plugins/fuel-desk` and enable it with
`eva plugins enable fuel-desk`. The CLI root is `eva fuel …` (no conflict with
built-in Eva commands).

## API key

An EIA API v2 key is **required**. Verified live 2027-01-02:

- Keyless `GET /v2/petroleum/pri/gnd/data/...` and the bare metadata route return
  HTTP 403 `{"error": {"code": "API_KEY_MISSING", "message": "No api_key was
  supplied. Please register for one at https://www.eia.gov/opendata/register.php"}}`.
- An invalid key returns HTTP 403 with `API_KEY_INVALID` (`"An invalid api_key was
  supplied. Get one at https://api.eia.gov:443"`).
- `DEMO_KEY` returned HTTP 200 for a single query but is a shared, heavily
  rate-limited demo credential: after a few matrix queries EIA answered HTTP 429
  `{"error": {"code": "OVER_RATE_LIMIT", ...}}`. The plugin never uses `DEMO_KEY`
  automatically.

Register a free key at <https://www.eia.gov/opendata/register.php>. Configure it in
either place (the setting wins when both are present):

1. Plugin setting: `eva config set --force plugins.entries.fuel-desk.settings.eia_api_key "YOUR_KEY"`
2. Environment: `EIA_API_KEY` in the profile `.env`

The key is sent only as the `api_key` query parameter to `api.eia.gov` and is
redacted (`[redacted]`) from every error message, status field, result and CLI error.
If `fuel_status` reports `key_configured: false` or a tool returns `ToolError`
`missing_key`, ask the user for a key — never invent one.

## Tools

All handlers return a dict on success and `hermes_sdk.ToolError` (never raise) on
failure; CLI failures exit `1` with `✗ …`.

### `fuel_status`

No arguments; **no network**. Returns `{ok, plugin, version, verified_date,
key_configured, key_source, key_setting, key_env, signup_url, docs_url, source,
coverage, unit, frequency, fuels, regions, geography_note, demo_key_note,
canada_note, cache, timeout_seconds, limits, caveats, notes}`.
`key_source` is `settings`, `env` or `null`; the key value is never returned.

### `fuel_prices`

| Argument | Type | Meaning |
|---|---|---|
| `fuel` | str, optional | `regular` (default), `midgrade`, `premium` or `diesel` |
| `region` | str, optional | `us` (default), `east_coast`, `midwest`, `gulf_coast`, `rocky_mountain`, `west_coast` |
| `weeks` | int, optional | 1–12 weekly points, default 1; returned newest-first |

Live EIA request: `GET https://api.eia.gov/v2/petroleum/pri/gnd/data/` with
`frequency=weekly`, `data[0]=value`, `facets[series][]=<series_id>`,
`sort[0][column]=period`, `sort[0][direction]=desc`, `length=<weeks>`, `api_key=…`.

Returns:

```json
{
  "ok": true,
  "fuel": "regular",
  "fuel_label": "Regular gasoline",
  "region": "us",
  "region_name": "United States",
  "padd": "U.S.",
  "unit": "$/gal",
  "frequency": "weekly",
  "series_id": "EMM_EPMR_PTE_NUS_DPG",
  "series_description": "U.S. Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)",
  "weeks": 1,
  "count": 1,
  "points": [{"period": "2026-12-28", "value": 3.318, "series_id": "EMM_EPMR_PTE_NUS_DPG"}],
  "latest": {"period": "2026-12-28", "value": 3.318, "series_id": "EMM_EPMR_PTE_NUS_DPG"},
  "period": "2026-12-28",
  "value": 3.318,
  "source": "EIA API v2",
  "dataset": "petroleum/pri/gnd",
  "docs_url": "https://www.eia.gov/opendata/",
  "retrieved_at": "2027-01-02T17:40:00Z",
  "note": "…"
}
```

`period` is the survey week-ending date (YYYY-MM-DD); `value` is a float in dollars
per gallon rounded by EIA to three decimals. Error reasons: `missing_key` (details
include `signup_url`), `invalid_key`, `invalid_fuel`, `invalid_region`,
`invalid_weeks`, `no_data`, `rate_limited`, `network`, `http`, `bad_request`,
`not_found`, `bad_upstream_response`, `too_large`, `error`.

### `fuel_regions`

Argument: `fuel` (optional, default `regular`). One authenticated EIA request fetches
the six verified series (US + five PADDs) and picks the newest point per region.

Returns `{ok, fuel, fuel_label, unit, frequency, count, regions, missing,
latest_period, source, dataset, docs_url, retrieved_at, note}` where each region is
`{region, name, padd, series_id, period, value}` in order `us`, `east_coast`,
`midwest`, `gulf_coast`, `rocky_mountain`, `west_coast`. Regions with no rows are
listed in `missing`; if none returned, `ToolError no_data`.

## Verified series matrix (live 2027-01-02)

EIA series pattern: `<PREFIX>_<PRODUCT>_PTE_<AREA>_DPG`, unit `$/GAL`, frequency
weekly. All 24 ids below are listed by
`https://api.eia.gov/v2/petroleum/pri/gnd/facet/series/` (311 series; dataset metadata
reports startPeriod 1990-08-20, endPeriod 2026-12-28).

| Fuel | Product code | Prefix | Series |
|---|---|---|---|
| `regular` | `EPMR` | `EMM` | `EMM_EPMR_PTE_<AREA>_DPG` |
| `midgrade` | `EPMM` | `EMM` | `EMM_EPMM_PTE_<AREA>_DPG` |
| `premium` | `EPMP` | `EMM` | `EMM_EPMP_PTE_<AREA>_DPG` |
| `diesel` | `EPD2D` | `EMD` | `EMD_EPD2D_PTE_<AREA>_DPG` |

| Region | PADD | AREA code |
|---|---|---|
| `us` | U.S. | `NUS` |
| `east_coast` | PADD 1 | `R10` |
| `midwest` | PADD 2 | `R20` |
| `gulf_coast` | PADD 3 | `R30` |
| `rocky_mountain` | PADD 4 | `R40` |
| `west_coast` | PADD 5 | `R50` |

Latest period observed 2026-12-28 (regular, $/gal): US 3.318, East Coast 3.261,
Midwest 3.046, Gulf Coast 2.902, Rocky Mountain 3.042, West Coast 4.424; US midgrade
3.953 (`EMM_EPMM_PTE_NUS_DPG`), US premium 4.356 (`EMM_EPMP_PTE_NUS_DPG`), US No 2
diesel 4.708 (`EMD_EPD2D_PTE_NUS_DPG`). Regular and midgrade were confirmed for all
six areas; premium and diesel ids come from the EIA facet metadata and US values were
confirmed live; a second DEMO_KEY matrix pass hit HTTP 429 before the remaining
premium/diesel regional rows were sampled.

## Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| `eia_api_key` | str | `""` | EIA API v2 key; falls back to `EIA_API_KEY` when blank. Sent only to `api.eia.gov`. |
| `request_timeout_seconds` | int | 15 | Per-request HTTP timeout (clamped 1–120) |

## Caveats

- **Weekly survey averages, not live prices.** `period` is the survey week-ending
  date; EIA normally publishes with a lag of several days to about a week.
- **Regional averages, not station prices.** Values cover the US or a whole PADD and
  cannot say what a specific gas station charges.
- **US only.** Canadian retail fuel prices are not covered — no clean open API was
  verified; use official Canadian sources manually. Only the verified geographies
  above are exposed (EIA also has state series in this dataset, not exposed here).
- **Diesel definition:** uses `EMD_EPD2D_PTE_*` ("No 2 Diesel Retail Prices"); EIA's
  ultra-low-sulfur diesel variant (`EMD_EPD2DXL0_PTE_*`) is not exposed.
- **Missing weeks** are omitted, not interpolated; values are rounded by EIA to three
  decimals.
- **Rate limits:** EIA limits API calls; HTTP 429 `OVER_RATE_LIMIT` maps to
  `ToolError rate_limited`. Do not loop or bulk-poll; each tool call makes one
  request.
- **Key handling:** keyless and invalid-key requests return HTTP 403; `DEMO_KEY` is
  shared and rate-limited quickly. The key is never logged or included in errors,
  status output or CLI output.

## Disclosure

Outbound requests go only over HTTPS GET to
`https://api.eia.gov/v2/petroleum/pri/gnd/data/` with the user's configured key as
the `api_key` query parameter. No telemetry, subprocesses, extra Python dependencies,
local files, caching or background polling. `fuel_status` makes no network requests.

## Tests

Offline suite (fake fetcher + monkeypatched `urllib.request.urlopen`):

```bash
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/fuel-desk/tests -q
```

Platforms: pure Python stdlib + `hermes_sdk`/pydantic; runs on NetBSD, FreeBSD,
Linux, macOS and Windows.
