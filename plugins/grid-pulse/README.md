# grid-pulse

Eva plugin `grid-pulse` — electricity grid carbon intensity, generation mix, day-ahead
price and US regional hourly demand/generation/interchange. Five tools plus the
`eva grid` CLI. Electricity Maps and EIA require their own API keys; IESO is not
implemented. No files, cache, telemetry, subprocesses or background polling.

## Tools (toolset `grid-pulse`)

| Tool | Arguments | Returns |
|---|---|---|
| `grid_status` | none | Provider configuration (configured flags only, never keys), endpoints, settings and notes. No network. |
| `grid_intensity` | `zone` | Electricity Maps v5 latest carbon intensity: `{ok, source, api_version, zone, carbon_intensity, unit, datetime, updated_at, is_estimated, estimation_method, emission_factor_type, flow_traced, temporal_granularity, fetched_at}`. Unit `gCO2eq/kWh`. |
| `grid_mix` | `zone` | Electricity Maps v5 latest electricity mix: `{ok, source, api_version, zone, unit, datetime, updated_at, breakdown_type, temporal_granularity, mix, flows, is_estimated, fetched_at}`. Generation values in MW; storage entries as `{charge, discharge}`; flows as `{imports, exports}`. |
| `grid_price` | `zone` | Electricity Maps v5 latest day-ahead price: `{ok, source, api_version, zone, price, unit, currency, datetime, updated_at, is_estimated, fetched_at}`. Unit `EUR/MWh` (EU day-ahead market). |
| `grid_us_region` | `region_code` (default `US48`), `metric` (default `demand`), `limit` (default 24) | EIA API v2 hourly series: `{ok, source, route, region, metric, metric_code, unit, total, count, observations, fetched_at, note}`. Each observation `{period, value, unit, respondent, respondent_name, type, type_name}`; unit normalized to `MWh`. |

All keyed tools return `hermes_sdk.ToolError` (never raise it) with a clear message
when the required token/key is missing, and avoid echoing keys or request URLs in
errors.

## CLI

```
eva grid status [--json]
eva grid intensity --zone ZONE [--json]
eva grid mix --zone ZONE [--json]
eva grid price --zone ZONE [--json]
eva grid us-region [--region US48] [--metric demand|forecast|net_generation|total_interchange] [--limit N] [--json]
```

CLI errors return exit status 1 with `Error: ...`.

## Settings (`plugins.entries.grid-pulse.settings`)

| Key | Default | Purpose |
|---|---|---|
| `electricitymaps_auth_token` | empty | Electricity Maps API token sent as the `auth-token` header. |
| `eia_api_key` | empty | EIA Open Data API v2 key sent as `api_key` (free at https://www.eia.gov/opendata/register.php). |
| `request_timeout_seconds` | 15 | Per-request HTTP timeout (1–120). |
| `max_results` | 24 | Default EIA hourly rows when `limit` is omitted (1–168). |

Keys are read with `services.settings.get(key, default)` and are never printed in
`grid_status` or errors.

## Endpoints and verification (January 2027)

### Electricity Maps — verified current API is v5

The task brief mentioned v4/v3 examples such as
`https://api.electricitymap.org/v3/carbon-intensity/latest?zone=`. Verification against
the provider's live documentation found:

- Current documentation (https://docs.electricitymaps.com/ and
  https://app.electricitymaps.com/llms.txt) states the base URL for every V5 endpoint
  is `https://api.electricitymaps.com/v5` and explicitly says v3/v4 are deprecated
  (kept for existing integrations). The v3 reference pages still exist at
  `https://app.electricitymaps.com/docs/v3/...` and show the legacy paths
  `v3/carbon-intensity/latest`, `v3/power-breakdown/latest`, `v3/day-ahead-price/latest`
  (and `v3/price-day-ahead/latest`), but carry a deprecated-version banner.
- The auth scheme is unchanged: API key in the `auth-token` header.
- This plugin therefore uses the verified v5 endpoints:
  - `GET https://api.electricitymaps.com/v5/carbon-intensity/actuals/latest?zone={zone}`
    → `{zone, unit, flowTraced, emissionFactorType, temporalGranularity, data: {value, datetime, updatedAt, source, isEstimated, estimationMethod, ...}}`.
  - `GET https://api.electricitymaps.com/v5/electricity-mix/actuals/latest?zone={zone}`
    → `{zone, unit: "MW", breakdownType, temporalGranularity, data: {datetime, mix: {source: {value...} | {charge, discharge...}, flows: {imports, exports}}}}`.
  - `GET https://api.electricitymaps.com/v5/day-ahead-price/actuals/latest?zone={zone}`
    → `{zone, unit, data: {value, datetime, updatedAt, ...}}` (day-ahead price is a
    Europe/Japan market signal; US prices are node-based LMP, not zone-based).
- Zone keys are validated (`[A-Za-z0-9._-]`, max 64 chars); no arbitrary URL is accepted.

If an older Electricity Maps key or contract requires v3, that is a known limitation
of this plugin's fixed v5 base URL; the provider deprecation notice and this note are
the reason.

### EIA API v2 — verified route

- Metadata check: `GET https://api.eia.gov/v2/electricity/rto/region-data/` (with a key)
  describes "Hourly Demand, Demand Forecast, Generation, and Interchange", frequency
  `hourly` (UTC), facets `respondent` and `type`, data column `value` in
  `megawatthours`.
- Facet check: `respondent` includes `US48` ("United States Lower 48"), `CISO`, `PJM`,
  `ERCO`, `MISO`, `ISNE`, `NYIS` and 70+ others.
- Plugin query: `GET https://api.eia.gov/v2/electricity/rto/region-data/data/` with
  `api_key`, `frequency=hourly`, `data[0]=value`, `facets[respondent][]={region}`,
  `facets[type][]={D|DF|NG|TI}`, `sort[0][column]=period`,
  `sort[0][direction]=desc`, `length={limit}`. `metric` maps demand → `D`, forecast →
  `DF`, net_generation → `NG`, total_interchange → `TI`. The plugin normalizes
  `value-units` `megawatthours` to `MWh`. These routes were verified from EIA's API
  metadata and documentation; live data values are not cached.

### IESO — intentionally skipped

IESO public data was considered, but no clean keyless JSON API could be verified;
scraping or undocumented endpoints are avoided. `grid_status` reports `ieso` as not
implemented. A future integration should only be added against a documented,
authorized feed.

## Data sources and licences

- Electricity Maps (https://www.electricitymaps.com/): proprietary API and data;
  Electricity Maps terms of use and API licence apply (https://electricitymaps.com/terms-of-use).
  Attribution to Electricity Maps when displaying its data.
- US Energy Information Administration (https://www.eia.gov/opendata/): US Government
  data; EIA API terms of service and Copyrights and Reuse Policy apply.
- Plugin code: MIT (see `LICENSE`).

## Development and tests (offline)

Tests inject a fake JSON fetcher into `GridStore` or monkeypatch
`urllib.request.urlopen`; no network is used.

```
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/grid-pulse/tests -q
```

## Limitations

- Electricity Maps zones are provider-defined keys; do not guess zone keys — check the
  provider's zones list. Carbon intensity and mix may include estimated data (see
  `is_estimated`).
- Day-ahead price coverage is primarily Europe; US LMP prices are addressed by pricing
  node and are not supported by `grid_price`.
- EIA-930 data is hourly UTC and may be revised by EIA; values are megawatthours for
  the hour as published.
- Grid data is informational only; use the relevant system operator for operational,
  trading or safety decisions, and keep call rates modest.
