# Tide Watch

Coastal water level, tide prediction and marine conditions for Eva — a first-party
plugin in the `AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `tide-watch`): `tide_status`, `tide_stations`,
  `tide_predictions`, `tide_current`, `marine_forecast`
- **CLI**: `eva tide status | stations | predictions | now | marine`
- **APIs**: NOAA Tides & Currents (CO-OPS datagetter + metadata API), Open-Meteo
  Marine API
- **Requires**: Eva `>=1.1.0`; Python standard library only; no API keys

## Install

```bash
eva plugins install tide-watch --enable
```

Both providers are keyless public APIs, so the plugin works immediately. Tide
Watch is informational only — it is **not** for navigation or safety decisions.
Official Coast Guard, NOAA and local authority notices always prevail.

## Coverage

| Source | Covers | Provides |
|---|---|---|
| NOAA Tides & Currents | US coasts and US territories, including Puerto Rico and the US Virgin Islands; a few non-US subordinate TEC prediction stations (e.g. Nassau, Bahamas); most other Caribbean islands are not covered | Tide predictions (MLLW) and observed water levels; station search |
| Open-Meteo Marine | Global ocean, including the Caribbean | Significant wave height, wave period, wave direction, sea surface temperature (3-day model forecast) |

Most other Caribbean islands have Open-Meteo marine conditions here but no NOAA
tide predictions. NOAA's catalog does include a few non-US subordinate `TEC…`
prediction stations (for example `TEC4623` Nassau, Bahamas), which were verified
live; search `tide_stations` before assuming an island is uncovered. NOAA
observed water levels come from US stations. There is no geocoding and no
navigation/safety layer.

## Tools

### `tide_status`

No arguments; no network request. Reports sources, providers, coverage notes,
the configured timeout, datum (`MLLW`), limits and the disclaimer.

```json
{
  "ok": true,
  "configured": true,
  "plugin": "tide-watch",
  "sources": {
    "noaa_datagetter": "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter",
    "noaa_stations": "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json",
    "open_meteo_marine": "https://marine-api.open-meteo.com/v1/marine"
  },
  "coverage": {...},
  "request_timeout_seconds": 20,
  "datum": "MLLW",
  "limits": {"max_prediction_days": 7, "max_stations": 20, ...},
  "notes": "…",
  "disclaimer": "…"
}
```

### `tide_stations`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string \| null | `null` | Name, US state/territory code or station id (case-insensitive; all words must match) |
| `lat` | float \| null | `null` | Latitude for nearest-station search; requires `lon` |
| `lon` | float \| null | `null` | Longitude for nearest-station search; requires `lat` |
| `limit` | int 1–20 | `10` | Maximum stations returned |

Provide `query` or both `lat` and `lon` (both may be combined: filter by query,
then rank by distance). Fetches the NOAA tide prediction station catalog
(`GET https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json?type=tidepredictions`)
and filters locally — the catalog is about 2 MB.

Returns `{ok, service, provider, query, center, limit, matched, returned,
truncated, stations, note, disclaimer, fetched_at}`. Each station carries
`{id, name, state, lat, lon, type, tide_type, time_meridian,
timezone_correction_hours, reference_id}`; in nearest mode each also has
`distance_km` (straight-line haversine).

### `tide_predictions`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `station` | string | required | NOAA station id (e.g. `8518750` for NEW YORK (The Battery)) |
| `date` | string \| null | `null` | Single date `YYYY-MM-DD`; cannot be combined with other date fields |
| `start_date` | string \| null | `null` | Range start `YYYY-MM-DD` (defaults to today UTC) |
| `end_date` | string \| null | `null` | Range end `YYYY-MM-DD` (defaults to `start_date + days - 1`) |
| `days` | int \| null | `1` | Days from `start_date` when `end_date` is omitted (1–7); cannot be combined with `date` or `end_date` |
| `high_low` | bool | `false` | Request only high/low events (NOAA `interval=hilo`) |

The whole range may span at most **7 calendar days**. Calls:

```text
GET https://api.tidesandcurrents.noaa.gov/api/prod/datagetter
    ?product=predictions&application=Eva&begin_date=YYYYMMDD&end_date=YYYYMMDD
    &datum=MLLW&station=<id>&time_zone=lst_ldt&units=english&format=json
    [&interval=hilo]
```

Returns `{ok, service, provider, station, datum, start_date, end_date,
time_zone, units, high_low, interval, count, predictions, time_note, note,
disclaimer, fetched_at}`. Each prediction is
`{time, value_ft, value_m}` (plus `type: "H" | "L"` when `high_low` is true).
Values are requested in feet and meters are derived (`ft × 0.3048`, rounded to
3 decimals). `time` is station local time (`lst_ldt`) exactly as NOAA publishes
it; NOAA supplies no UTC offset. Predictions are astronomical tides referenced
to MLLW and exclude storm surge, wind setup and river flow.

### `tide_current`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `station` | string | required | NOAA station id with a water level sensor |

Fetches observed water level for a four-day window around today (UTC) so the
latest observation is found across station time zones, then picks the newest
valid row. Calls the same datagetter with `product=water_level`.

Returns `{ok, service, provider, station, datum, units, window, count, latest,
time_note, note, disclaimer, fetched_at}`. `station` is NOAA metadata
`{id, name, lat, lon}`; `latest` is
`{time, value_ft, value_m, sigma_ft, sigma_m, flags, quality, quality_label}`
or `null` (with `message`) when the station reports no water levels. Quality
`p` = preliminary (subject to revision), `v` = verified.

### `marine_forecast`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `latitude` | float | required | Decimal degrees, −90 to 90 |
| `longitude` | float | required | Decimal degrees, −180 to 180 |

Calls Open-Meteo Marine:

```text
GET https://marine-api.open-meteo.com/v1/marine
    ?latitude=<lat>&longitude=<lon>
    &hourly=wave_height,wave_period,wave_direction,sea_surface_temperature
    &current=wave_height,wave_period,sea_surface_temperature&forecast_days=3
```

Returns `{ok, service, provider, location, timezone, timezone_abbreviation,
utc_offset_seconds, forecast_days, units, current, hourly, hourly_available,
hourly_window_hours, summary, note, disclaimer, fetched_at}`.

- `current`: `{time, wave_height_m, wave_height_ft, wave_period_s,
  sea_surface_temperature_c, sea_surface_temperature_f}` or `null`.
- `hourly`: next 24 hourly points from the current time (or the first 24 when no
  current time is returned), each `{time, wave_height_m, wave_height_ft,
  wave_period_s, wave_direction_deg, sea_surface_temperature_c,
  sea_surface_temperature_f}`. Missing model values are `null`.
- `summary`: `{hours, wave_height_m_min, wave_height_m_max, wave_height_ft_max,
  wave_period_s_min, wave_period_s_max, sea_surface_temperature_c_min,
  sea_surface_temperature_c_max, sea_surface_temperature_c_mean}` over the 24h
  window (ignoring nulls).

Units are normalized to metres/feet, seconds, degrees and °C/°F. `wave_height`
is Open-Meteo's significant wave height; times use the returned timezone
(GMT/UTC by default). The value is a model forecast for the nearest grid point,
not an observation.

## CLI

```bash
eva tide                                                            # usage
eva tide status [--json]
eva tide stations (--query TEXT | --lat LAT --lon LON) [--limit N] [--json]
eva tide predictions --station ID [--date YYYY-MM-DD]
    [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--days N]
    [--high-low] [--json]
eva tide now --station ID [--json]
eva tide marine --lat LAT --lon LON [--json]
```

Errors exit `1` with an `✗ …` line. `--station`, `--lat`/`--lon` and station
search arguments are validated before any request.

## Settings and keys

No API keys. One optional setting:

| Setting | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `20` | Per-request timeout for NOAA and Open-Meteo calls (5–120) |

The NOAA datagetter accepts ranges longer than 7 days, but this plugin caps
prediction requests at 7 calendar days to keep responses small. Station ids are
validated (`[A-Za-z0-9]{4,16}`) and only ever sent as query parameters — tool
arguments are never used as URLs. All endpoints are fixed HTTPS constants.

## Data sources, terms and disclosure

- **Network**: read-only HTTPS GETs to
  `api.tidesandcurrents.noaa.gov` and `marine-api.open-meteo.com` only, via
  stdlib `urllib` with explicit timeout and an 8 MB response size cap. No
  telemetry, no subprocesses, no background jobs, nothing written to disk.
- **API keys**: none required or accepted.
- **NOAA**: US Government public data; tide predictions and observed water
  levels referenced to MLLW, times in station local time. Preliminary
  observations (`quality: "p"`) may be revised. Coverage is primarily US coasts
  and US territories, plus a few non-US subordinate TEC prediction stations;
  most other Caribbean islands have no NOAA stations.
- **Open-Meteo**: marine model forecast with global coverage; free public API
  for non-commercial use subject to Open-Meteo's terms and attribution. Values
  are model output for the nearest grid cell and may be null near coasts or for
  unsupported variables.
- **Safety**: Tide Watch is informational only and is not a navigation or
  safety product. For any life-safety or marine decision, follow official Coast
  Guard notices, NOAA forecasts/warnings and local authority instructions.

Endpoints verified live on 2027-01-02: NOAA `predictions` (english and metric,
with and without `interval=hilo`, including PR station `9755371` and non-US
subordinate station `TEC4623` Nassau), `water_level` (including the bounded
window and HTTP 400 error shape), `mdapi stations.json?type=tidepredictions`
(name/nearest searches and station counts), and Open-Meteo Marine (current +
3-day hourly for San Juan PR and Bridgetown Barbados, plus its error shape).
Offline tests use fixtures and do not touch the network.

## Tests

Fully offline (fake fetcher replaces `store.fetch_json`; `urllib.request.urlopen`
is monkeypatched for transport tests; no network, no subprocesses):

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/tide-watch/tests -q
```

Coverage: manifest/CLI registration, status and timeout clamping, station
search/filter/nearest/limit/validation, predictions parameter encoding, date and
range rules, high/low mode, normalization and malformed rows, water-level latest
selection, empty stations and provider errors, marine current/next-24h/summary
with nulls, coordinate validation, `ToolError` returns (handlers never raise),
`fetch_json` HTTPS guard/HTTP error mapping/size cap/JSON validation, `TestHost`
tool calls and CLI output/exit codes.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS,
Windows, FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object and tool declarations |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | HTTP transport, validation, NOAA/Open-Meteo calls and normalization |
| `cli.py` | `eva tide …` formatting |
| `tests/` | Offline tests and test support module |
