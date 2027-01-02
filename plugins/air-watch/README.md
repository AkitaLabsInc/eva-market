# air-watch

Eva plugin `air-watch` — current air quality and a 2-day hourly forecast. Open-Meteo is
keyless and always available; US EPA AirNow and PurpleAir observations join in when
their API keys are configured. Three tools plus the `eva air` CLI; no files, cache,
telemetry, subprocesses or background polling.

## Tools (toolset `air-watch`)

| Tool | Arguments | What it returns |
|---|---|---|
| `air_status` | none | Configured sources (without revealing keys), settings, endpoints and notes. No network. |
| `air_current` | `lat`, `lon`, optional `sources`, optional `radius_km` | Envelope `{ok, fetched_at, count, observations, sources, errors, skipped, query, note}`. Open-Meteo always; AirNow and PurpleAir when keyed/requested. |
| `air_forecast` | `lat`, `lon` | Envelope `{ok, source, fetched_at, location, timezone, units, count, hours, errors, note}` with up to 48 hourly `{time, pm2_5, us_aqi, category}` rows. |

### How sources combine

- **Open-Meteo** (no key): `current=pm2_5,pm10,us_aqi,carbon_monoxide,nitrogen_dioxide,ozone`
  and `hourly=pm2_5,us_aqi&forecast_days=2&timezone=UTC` at
  `https://air-quality-api.open-meteo.com/v1/air-quality`. One observation with flat
  pollutant values, `us_aqi`, derived `category`, units, time and location.
- **AirNow** (optional `airnow_api_key` setting): current observations within 25 miles of
  the point; rows are grouped by reporting area/state/date/hour/timezone with a
  `parameters` map (e.g. `PM2.5`, `O3`) and `us_aqi` = maximum AQI across reported
  parameters for that group. Coordinates are included when the API publishes them.
- **PurpleAir** (optional `purpleair_api_key` setting, sent as `X-API-Key`): nearby
  sensors inside a bounding box built from the query point and `radius_km`
  (default `purpleair_radius_km` = 10 km), sorted nearest-first. Each observation has
  `sensor_id`, `name`, raw `pm2_5`/`pm2_5_10minute` in µg/m³, coordinates and
  `distance_km`. PurpleAir is raw sensor PM2.5, **not** a regulatory AQI; no AQI is
  invented for it.

Missing keys degrade gracefully: when `sources` is omitted the default is Open-Meteo
plus only the keyed sources that are configured, and the others are listed in `skipped`
with a reason. If `sources` explicitly names a source whose key is missing, that source
is reported in `errors`; the call returns a `ToolError` only if no requested source
succeeded.

`sources` accepts a comma-separated string or a list using `open-meteo`, `airnow`,
`purpleair` (case-insensitive). Unknown source names are rejected with a `ToolError`.

## CLI

```
eva air status [--json]
eva air current --lat LAT --lon LON [--sources open-meteo,airnow,purpleair] [--radius-km N] [--json]
eva air forecast --lat LAT --lon LON [--json]
```

CLI errors return exit status 1 with `Error: ...`; tool handlers return
`hermes_sdk.ToolError` (never raise it) on expected errors.

## Settings (`plugins.entries.air-watch.settings`)

| Key | Default | Purpose |
|---|---|---|
| `airnow_api_key` | empty | Optional AirNow key (query parameter `API_KEY`). |
| `purpleair_api_key` | empty | Optional PurpleAir key (header `X-API-Key`). |
| `request_timeout_seconds` | 15 | Per-request HTTP timeout (1–120). |
| `purpleair_radius_km` | 10.0 | Default PurpleAir search radius (1–100 km). |
| `max_results` | 50 | Cap on PurpleAir sensors / forecast hours (1–200). |

Keys are read with `services.settings.get(key, default)`, sent only to their own
service, and never included in results or error messages. Error text avoids echoing the
request URL because AirNow carries `API_KEY` in its query string.

## Endpoints and response notes (verified January 2027)

- **Open-Meteo Air Quality**: `GET https://air-quality-api.open-meteo.com/v1/air-quality`
  with `latitude`, `longitude`, `current`, `hourly`, `forecast_days=2` and
  `timezone=UTC`. Current values use `current` and `current_units`; forecast uses
  parallel `hourly.time`, `hourly.pm2_5` and `hourly.us_aqi` arrays. US EPA category is
  derived from the numeric US AQI (≤50 Good, ≤100 Moderate, ≤150 Unhealthy for
  Sensitive Groups, ≤200 Unhealthy, ≤300 Very Unhealthy, >300 Hazardous).
- **AirNow**: `GET https://www.airnowapi.org/aq/observation/latLong/current/` with
  `format=application/json`, `latitude`, `longitude`, `distance=25`, `API_KEY`. Returns a
  JSON list of parameter observations per reporting area. If AirNow returns an object
  (for example an error body), the plugin reports a bad upstream response. AirNow is
  US-only (including some border areas).
- **PurpleAir**: `GET https://api.purpleair.com/v1/sensors` with
  `fields=name,pm2.5_10minute,latitude,longitude`, `nwlng`, `nwlat`, `selng`, `selat`
  and `X-API-Key` header. Returns `{fields: [...], data: [[...], ...]}`; rows are mapped
  by the returned `fields` array. Rows missing PM2.5 or coordinates are skipped.
- No unverified scraping or undocumented endpoints are used. All URLs are fixed base
  URLs with parameters passed via `urllib.parse.urlencode`; no tool argument can supply
  an arbitrary URL.

## Data sources and licences

- Open-Meteo (https://open-meteo.com/): free keyless API; data is published under
  CC BY 4.0 with attribution to Open-Meteo and its underlying data providers (including
  CAMS/Copernicus for air quality); check Open-Meteo terms for commercial use.
- AirNow (https://www.airnowapi.org/): US EPA / interagency air quality data; AirNow API
  terms of use apply; attribution to AirNow and the reporting agencies.
- PurpleAir (https://www2.purpleair.com/): sensor data; PurpleAir API terms apply;
  PurpleAir sensors are community/private instruments and not regulatory monitors.
- Plugin code: MIT (see `LICENSE`).

## Development and tests (offline)

Tests inject a fake JSON fetcher into `AirStore` or monkeypatch
`urllib.request.urlopen`; no network is used.

```
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/air-watch/tests -q
```

## Limitations

- Informational only — not medical, regulatory or emergency advice. For health decisions
  follow local health authorities and official air quality advisories.
- AirNow/PurpleAir coverage is uneven; PurpleAir readings are uncalibrated/low-cost
  sensor PM2.5 and should not be treated as regulatory monitor values.
- Open-Meteo is a model/aggregation service; its "current" values may be interpolated
  or lagged, and its US AQI is one published estimate, not necessarily an official
  monitor reading.
- Live per-call fetches with no cache: keep call frequency modest and respect each
  provider's rate limits and terms.
