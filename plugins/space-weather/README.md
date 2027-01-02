# space-weather

Eva plugin `space-weather` — keyless NOAA Space Weather Prediction Center (SWPC)
monitoring: planetary Kp index with a derived G scale, real-time solar wind
plasma, recent SWPC alerts, and the OVATION aurora grid.

Informational only. Official NOAA SWPC advisories prevail for every decision.

## Install

From the Eva Market listing (once published):

```bash
eva plugins install space-weather --enable
```

For a local checkout of this monorepo:

```bash
eva plugins validate /path/to/eva-market/plugins/space-weather --require-sdk
```

No API key, account, extra Python package or system dependency is required.

## Tools (`toolset: space-weather`)

| Tool | Arguments | Returns |
|---|---|---|
| `space_status` | none | Source registry, live-verification notes (2027-01-02), limits, settings and caveats. Offline metadata; no network call. |
| `space_kp` | `hours` 1-48 (default 24) | `{ok, fetched_at, hours, count, points, current, latest_kp, latest_time_utc, max_kp, max_kp_time_utc, max_g_scale, storm_rows, summary, g_scale_basis, source, note}`. Each point: `{time_utc, kp, g_scale, g_scale_derived, a_running, station_count}`. |
| `space_solar_wind` | `hours` 1-24 (default 24) | `{ok, fetched_at, hours, count, returned_points, downsampled, max_points, points, latest, metrics, sources, active_only, source, note}`. `points` sampled to at most 120 rows of `{time_utc, speed_km_s, density_p_cm3, temperature_k, source}`; `metrics.speed_km_s`, `metrics.density_p_cm3` and `metrics.temperature_k` carry `latest/min/max/avg` over every row in the window. |
| `space_alerts` | `limit` 1-20 (default 10) | `{ok, fetched_at, limit, count, total, alerts, source, note}`. Each alert: `{issued, product, message}` newest first, message as published. |
| `space_aurora` | optional `lat`, `lon` | `{ok, fetched_at, observation_time, forecast_time, data_format, grid, query, source, note}`. With `lat`+`lon`, `query` is `{lat, lon, grid_lon, grid_lat, distance_degrees, probability_percent}`; without coordinates `query` is `null` and only the grid summary is returned. |

Every handler returns a `hermes_sdk.ToolError` (never raises) with
`details.reason` on failure: `invalid_arguments`, `network`, `http`,
`too_large`, `bad_upstream_response` or `error`.

### G scale is derived

`g_scale` is computed from Kp — `G1` for Kp 5.x, `G2` for 6.x, `G3` for 7.x,
`G4` for 8.x, `G5` for 9.x (Kp 5=G1 ... 9=G5, null below 5). Every row carries
`g_scale_derived: true` when present and every result carries `g_scale_basis`;
this is a convenience normalization, not an official NOAA scale product.

## CLI (`eva space …`)

```bash
eva space status [--json]
eva space kp [--hours N] [--json]
eva space wind [--hours N] [--json]
eva space alerts [--limit N] [--json]
eva space aurora [--lat LAT --lon LON] [--json]
```

All commands print human-readable text by default and JSON with `--json`.
Errors print `✗ …` and exit with status 1. `eva space aurora --lat 43.65
--lon -79.38 --json` looks up the nearest OVATION grid cell; omit both
coordinates for the grid summary. The CLI root is `space` (no conflict with a
built-in or market plugin command was found statically on 2027-01-02).

## Data sources (verified live 2027-01-02)

All endpoints are keyless HTTPS on `services.swpc.noaa.gov` and were fetched
with curl from the build host:

- **Planetary Kp** — `https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json`
  HTTP 200, JSON list of `{time_tag, Kp, a_running, station_count}` at 3-hour
  cadence covering 7 days (61 rows on the check date). `time_tag` is UTC.
- **Solar wind plasma** — `https://services.swpc.noaa.gov/json/rtsw/rtsw_wind_1m.json`
  HTTP 200, ~2.8 MB, 3,979 one-minute rows covering 24 hours (newest first),
  keys including `time_tag`, `active`, `source`, `proton_speed`,
  `proton_density`, `proton_temperature`. On the check date `active: true` rows
  were spacecraft `SOLAR1` (1,420 rows), alongside inactive `ACE` and `IMAP`
  rows. Rows with `active: true` are preferred; if none exist all usable rows
  are used and the response lists `sources`.
  - The previously documented `https://services.swpc.noaa.gov/products/solar-wind/plasma-1-day.json`
    returned **HTTP 404** on 2027-01-02, as did `plasma-1-hour`, `plasma-6-hour`
    and the `/products/solar-wind/` directory listing. The RTSW endpoint above
    is the verified equivalent and is used instead.
- **Alerts** — `https://services.swpc.noaa.gov/products/alerts.json`
  HTTP 200, JSON list of `{product_id, issue_datetime, message}`, newest first
  (86 entries on 2027-01-02 covering 2026-12-04 through 2027-01-02, mixing
  alerts, warnings, watches and summaries).
- **OVATION aurora** — `https://services.swpc.noaa.gov/json/ovation_aurora_latest.json`
  HTTP 200, ~0.9 MB JSON object with `Observation Time`, `Forecast Time`,
  `Data Format` (`[Longitude, Latitude, Aurora]`) and `coordinates`: 65,160
  one-degree triples `[lon 0..359, lat -90..90, aurora]`.

## Disclosure

- **Network:** only the four fixed `services.swpc.noaa.gov` HTTPS URLs above;
  every data call fetches live. No tool argument ever becomes a URL.
- **Transport:** Python standard library `urllib.request` only, with a 15-second
  default timeout (configurable 1-120 s), a descriptive `User-Agent`
  (`EvaSpaceWeather/0.1`), `Accept: application/json`, and an 8 MiB response
  cap. HTTPS only; no redirects to other hosts are followed as data sources.
- **No key, no telemetry, no subprocesses, no files, no cache, no database.**
  Nothing is written to disk and no personal data is collected.
- **Settings:** `plugins.entries.space-weather.settings.request_timeout_seconds`
  (default 15, range 1-120). Set with
  `eva config set --force plugins.entries.space-weather.settings.request_timeout_seconds 20`.

## Caveats

- **Informational only — never official safety advice.** Official NOAA SWPC
  advisories, warnings and watches prevail. Do not use this plugin for
  life-safety, aviation, grid or HF-radio operational decisions.
- **Derived G scale.** `g_scale` is derived locally from Kp and labelled
  derived; it is not an official NOAA scale bulletin.
- **Alerts feed is mixed and not real-time-filtered.** `space_alerts` returns
  the newest `limit` entries from a feed that mixes product types and retains
  older items (weeks of history on the check date). Always read `issued` and
  the message; a quiet result does not mean no alerts exist outside the limit.
- **Solar wind is sampled.** `points` is evenly sampled to at most 120 rows so
  a 24-hour, 1-minute window does not flood context; `metrics` summarizes every
  row in the window. Active-spacecraft selection keeps one source when
  available; values are as published, not quality-flagged beyond `active`.
- **Aurora is a 1-degree grid.** Lookup snaps to the nearest grid cell with
  longitude wrap-around and does not interpolate. `probability_percent` is the
  published OVATION grid value (0-100 scale) at that cell: NOAA describes
  OVATION as aurora intensity and notes that viewing probability can be
  derived linearly, so the plugin applies no conversion — it is not a local
  forecast or visibility guarantee. Cloud cover, daylight and local horizon are
  not considered.
- **No cache/polling.** Each call hits SWPC live; avoid tight loops and respect
  NOAA usage policies.

## Tests

Offline suite (injected fake fetcher and monkeypatched `urllib.request.urlopen`;
no network):

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/space-weather/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `math`, `datetime`) plus the
Eva `hermes_sdk`/pydantic runtime already present in Eva. Works on NetBSD,
FreeBSD, Linux, macOS and Windows; no platform-specific code, no compiled
dependencies.
