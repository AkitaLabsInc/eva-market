# climate-desk

Eva plugin `climate-desk` — keyless historical climate/weather data from
[NASA POWER](https://power.larc.nasa.gov/), with **no API key**. Daily,
monthly/annual and climatology point time series on the native 0.5° × 0.625°
meteorology grid.

## Install

```bash
eva plugins install climate-desk --enable
# or from a checkout:
eva plugins validate /srv/eva-market/plugins/climate-desk --require-sdk
```

Requires Eva `>=1.1.0`. No Python dependencies beyond the standard library and
`hermes_sdk`; no API key, account or settings are required.

## Tools (toolset `climate-desk`)

| Tool | Arguments | Returns |
|---|---|---|
| `climate_status` | none | `{ok, plugin, version, keyless, verified_on, sources, coverage, resolution, latency, parameters, limits, settings, timeout_seconds, user_agent, attribution, licence, field_notes, caveats, notes}` — no network |
| `climate_daily` | `lat`, `lon`, optional `start_date`/`end_date` (YYYY-MM-DD; omit both for last 30 days UTC), optional `parameters` | `{ok, plugin, lat, lon, start_date, end_date, parameters, days, summary, summary_units, missing_dates, field_notes, grid_cell, source, upstream_sources, time_standard, verified_on, attribution, notes}` |
| `climate_monthly` | `lat`, `lon`, optional `year` OR `start_year`+`end_year` (default previous complete UTC year), optional `parameters` | `{ok, plugin, lat, lon, start_year, end_year, parameters, months, annual, summary, field_notes, grid_cell, source, upstream_sources, time_standard, verified_on, attribution, notes}` |
| `climate_normals` | `lat`, `lon`, optional `baseline_start`/`baseline_end` (default 1991–2020), optional `parameters` | `{ok, plugin, lat, lon, baseline, baseline_start, baseline_end, parameters, months, annual, field_notes, grid_cell, source, upstream_sources, time_standard, header_range, verified_on, attribution, notes}` |

`parameters` accepts a comma-separated string or a list; supported codes
(default all six):

| Code | Daily field | Monthly/normals field | Units | Meaning |
|---|---|---|---|---|
| `T2M` | `tmean_c` | `tmean_c` | °C | 2 m mean temperature |
| `T2M_MAX` | `tmax_c` | `tmax_extreme_c` | °C | daily max; monthly/climatology period **extreme** (see below) |
| `T2M_MIN` | `tmin_c` | `tmin_extreme_c` | °C | daily min; monthly/climatology period **extreme** (see below) |
| `PRECTOTCORR` | `precip_mm` | `precip_mm_per_day` (+ derived `precip_mm` monthly) | mm/day | bias-corrected precipitation |
| `RH2M` | `humidity_pct` | `humidity_pct` | % | relative humidity at 2 m |
| `WS2M` | `wind_ms` | `wind_ms` | m/s | wind speed at 2 m |

### `climate_daily` shape

```json
{
  "ok": true,
  "plugin": "climate-desk",
  "lat": 43.6532,
  "lon": -79.3832,
  "start_date": "2026-01-01",
  "end_date": "2026-01-05",
  "parameters": ["T2M", "T2M_MAX", "T2M_MIN", "PRECTOTCORR", "RH2M", "WS2M"],
  "days": [
    {
      "date": "2026-01-01",
      "tmean_c": -6.25,
      "tmax_c": -2.77,
      "tmin_c": -8.22,
      "precip_mm": 0.47,
      "humidity_pct": 82.18,
      "wind_ms": 7.22
    }
  ],
  "summary": {
    "days": 5,
    "requested_days": 5,
    "days_with_data": 5,
    "missing_days": 0,
    "tmax_avg": -0.72,
    "tmin_avg": -4.97,
    "tmean_avg": -3.27,
    "precip_total_mm": 5.45,
    "precip_days": 5,
    "humidity_avg": 80.74,
    "wind_avg": 5.94
  },
  "summary_units": {"tmax_avg": "C", "tmin_avg": "C", "tmean_avg": "C", "precip_total_mm": "mm", "humidity_avg": "%", "wind_avg": "m/s"},
  "missing_dates": [],
  "grid_cell": {"lat": 43.653, "lon": -79.383, "elevation_m": 98.64},
  "source": "NASA POWER",
  "upstream_sources": ["MERRA2", "POWER"],
  "time_standard": "UTC",
  "verified_on": "2027-01-02"
}
```

- Only requested parameter fields appear in `days`; a requested field whose
  upstream value is the `-999.0` fill value is `null`. Every requested date
  appears in `days` (null-only days are counted in `missing_days` and listed in
  `missing_dates`).
- `summary.days` is the number of dates in `days` (`requested_days`);
  `days_with_data` counts dates with at least one non-null value.
- `precip_total_mm` sums available daily values; `precip_days` is how many days
  contributed, so read it with `missing_days` when data is incomplete.
- All requested dates must be within `1981-01-01 .. today (UTC)`, range
  `<= 366 days`; omitting both dates returns the last 30 days ending today UTC.
- `grid_cell` shows the NASA POWER grid cell centre/elevation that the point
  resolved to (requested coordinates are snapped to the cell by POWER).

### `climate_monthly` shape

```json
{
  "ok": true,
  "plugin": "climate-desk",
  "lat": 43.6532,
  "lon": -79.3832,
  "start_year": 2025,
  "end_year": 2025,
  "parameters": ["T2M", "T2M_MAX", "T2M_MIN", "PRECTOTCORR", "RH2M", "WS2M"],
  "months": [
    {
      "month": "2025-01",
      "tmean_c": -2.83,
      "tmax_extreme_c": 3.98,
      "tmin_extreme_c": -12.29,
      "precip_mm": 21.39,
      "precip_mm_per_day": 0.69,
      "humidity_pct": 81.47,
      "wind_ms": 6.78
    }
  ],
  "annual": [
    {
      "year": "2025",
      "tmean_c": 9.76,
      "tmax_extreme_c": 31.37,
      "tmin_extreme_c": -12.29,
      "precip_mm": 543.85,
      "precip_mm_per_day": 1.49,
      "humidity_pct": 75.27,
      "wind_ms": 4.47
    }
  ],
  "summary": {"months": 12, "months_with_data": 12, "missing_months": 0},
  "field_notes": {},
  "grid_cell": {"lat": 43.653, "lon": -79.383, "elevation_m": 98.64},
  "source": "NASA POWER",
  "upstream_sources": ["MERRA2", "POWER"],
  "time_standard": "UTC",
  "verified_on": "2027-01-02"
}
```

- **T2M_MAX/T2M_MIN are period extremes upstream.** Live probes on 2027-01-02
  showed NASA POWER's monthly `T2M_MAX` is the highest daily maximum in the
  month (e.g. 2025-07 = 31.37 °C) and the annual `YYYY13` value is the max
  across months; `T2M_MIN` is likewise the lowest daily minimum (annual =
  min across months). They are **not** average daily maxima/minima, so this
  plugin names them `tmax_extreme_c`/`tmin_extreme_c` instead of `tmax_c`/
  `tmin_c` (daily-only fields keep `tmax_c`/`tmin_c`, which are true daily
  values).
- **Precipitation units.** Upstream monthly `PRECTOTCORR` is a mean daily rate
  in `mm/day`, not a monthly total. The plugin preserves it as
  `precip_mm_per_day` and derives `precip_mm = rate × calendar days in month`
  (for annual entries, days in year: 365/366). Nulls propagate.
- Upstream also returns a `YYYY13` annual aggregate; it is normalized into
  `annual` with `year: "YYYY"` and not mixed into `months`.
- `year` gives one year; `start_year`+`end_year` gives a range (max 10 years);
  omitting all three defaults to the previous complete UTC year. Future years
  are rejected. Missing/fill months appear with `null` fields and are counted
  in `summary.missing_months`.

### `climate_normals` shape (climatology)

```json
{
  "ok": true,
  "plugin": "climate-desk",
  "lat": 43.6532,
  "lon": -79.3832,
  "baseline": "1991-2020",
  "baseline_start": 1991,
  "baseline_end": 2020,
  "parameters": ["T2M", "T2M_MAX", "T2M_MIN", "PRECTOTCORR", "RH2M", "WS2M"],
  "months": [
    {
      "month": "JAN",
      "tmean_c": -3.09,
      "tmax_extreme_c": 11.37,
      "tmin_extreme_c": -20.15,
      "precip_mm_per_day": 1.55,
      "humidity_pct": 85.61,
      "wind_ms": 5.59
    }
  ],
  "annual": {
    "tmean_c": 8.59,
    "tmax_extreme_c": 32.22,
    "tmin_extreme_c": -22.56,
    "precip_mm_per_day": 1.95,
    "humidity_pct": 78.54,
    "wind_ms": 4.07
  },
  "time_standard": "LST",
  "header_range": "30-year Meteorological and Solar Monthly & Annual Climatologies (January 1991 - December 2020)",
  "source": "NASA POWER",
  "verified_on": "2027-01-02"
}
```

- Uses `GET .../temporal/climatology/point?...&start=YYYY&end=YYYY`; live
  verification on 2027-01-02 confirmed `start=1991&end=2020` returns a custom
  30-year baseline with header range "January 1991 - December 2020". Without
  `start`/`end` the endpoint returns POWER's precomputed 25-year baseline
  January 2001 – December 2025; the plugin defaults to 1991–2020 via explicit
  years and accepts baselines 1981..current UTC year up to 30 years.
- **Again, T2M_MAX/T2M_MIN climatology values are baseline extremes**, not
  normal average daily max/min: e.g. live 1991–2020 at Toronto gave
  `T2M_MAX` JAN 11.37 °C / ANN 32.22 °C and `T2M_MIN` JAN −20.15 °C / ANN
  −22.56 °C (Phoenix `T2M_MAX` JUL 50.62 °C), where ANN equals the max/min
  across months. Normalized as `tmax_extreme_c`/`tmin_extreme_c`.
- `precip_mm_per_day` is the baseline mean daily precipitation rate (mm/day),
  not a monthly total.
- Header `time_standard` is `LST` as reported by POWER for climatology (daily
  and monthly calls request `UTC`).

## CLI

```text
eva climate status [--json]
eva climate daily LAT LON [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--parameters T2M,T2M_MAX,...] [--json]
eva climate monthly LAT LON [--year YYYY] [--start-year YYYY --end-year YYYY] [--parameters ...] [--json]
eva climate normals LAT LON [--baseline-start YYYY] [--baseline-end YYYY] [--parameters ...] [--json]
```

CLI failures exit `1` with an `✗ …` message; success exits `0`. `eva climate`
prints usage. No built-in or other plugin CLI command named `climate` was found
in the static CLI inventory when built; if one ever appears, the root can fall
back to `climate-desk`.

## API notes (verified live 2027-01-02)

- **Daily**: `GET https://power.larc.nasa.gov/api/temporal/daily/point?parameters=T2M,T2M_MAX,T2M_MIN,PRECTOTCORR,RH2M,WS2M&community=RE&longitude=-79.3832&latitude=43.6532&start=20260101&end=20260131&format=JSON&time-standard=UTC`
  returned `{type, geometry, properties, header, messages, parameters, times}`
  with values under `properties.parameter.<CODE>.<YYYYMMDD>`, `header.fill_value
  = -999.0`, units C / C / C / mm/day / % / m/s. `time-standard=UTC` is
  accepted and reflected in `header.time_standard`; without it daily defaults
  to LST. Recent days (e.g. 2026-12-31..2027-01-02 when probed on 2027-01-02)
  returned `-999.0` while 2026-12-28..30 had values — about a 2-day
  near-real-time lag. The response geometry snapped the requested point to
  `[-79.383, 43.653, 98.64]`.
- **Monthly**: `GET .../api/temporal/monthly/point?...&start=2025&end=2025&format=JSON&time-standard=UTC`
  requires **year** start/end (`start=202501`/`20250101` returned HTTP 422
  "correct start date formatting"). Response includes `YYYYMM` keys plus a
  `YYYY13` annual aggregate; `time-standard=UTC` accepted. 2026 data was
  available through November while December 2026 was `-999.0` on 2027-01-02
  (monthly lag ~1 month).
- **Climatology**: `GET .../api/temporal/climatology/point?...&format=JSON`
  returns the precomputed 25-year baseline January 2001 – December 2025
  (`header.range`); adding `start=1991&end=2020` returns a custom 30-year
  baseline January 1991 – December 2020 (verified HTTP 200). Keys are
  `JAN..DEC` plus `ANN`; `time_standard` is `LST`. Passing `start=202001`
  (month format) to climatology returned HTTP 422; years (`YYYY`) are correct.
- **Errors**: bad parameter names return HTTP 422 with
  `{"header": "...failed...", "messages": ["One of your parameters is
  incorrect: ..."]}`; bad coordinates return HTTP 422 `{"detail": [...]}`;
  malformed dates return HTTP 422 with messages. The plugin validates inputs
  locally and surfaces upstream 400/422 bodies as `upstream_error`.
- **Single source**: NASA POWER is the only data source. No Open-Meteo or
  other archive fallback is implemented; failures surface as `ToolError`
  (`reason: "network"`/`"http"`/`"upstream_error"`/`"rate_limit"`) rather than
  silently switching datasets.
- **Resolution**: NASA POWER documents the meteorology at native MERRA-2 /
  GEOS-IT resolution 0.5° latitude × 0.625° longitude (solar is 1° × 1° and
  not used here). Requests at finer resolution resolve to the same grid cell.
- **Latency/quality**: GEOS-IT near-real-time values are appended with ~2-day
  latency; MERRA-2 climate-quality values replace them within 2–3 months and
  POWER data can be revised. For climate-trend analysis, end the window ~2
  months behind real time.

## Attribution, licence and caveats

- **Reanalysis, not measurements: not station measurements.** NASA POWER
  meteorology is a modelled assimilation product (MERRA-2 / GEOS-IT); values
  are averages over a ~50 km grid cell, not station readings. Local
  microclimates, elevation, urban heat effects and station readings can differ
  materially. `grid_cell` reports the resolved cell centre/elevation returned
  by POWER.
- **Historical, not a forecast.** Do not use these values for future weather;
  use a weather-forecast service for that.
- **Data lag and revisions.** Recent days/months can be `null` (fill `-999.0`
  mapped to null); near-real-time values may later be replaced by MERRA-2 and
  revised. Monthly precipitation totals can undercount when days are missing.
- **T2M_MAX/T2M_MIN are extremes on monthly/climatology endpoints** (highest
  daily max / lowest daily min in the month or baseline), not average daily
  maxima/minima; exposed as `tmax_extreme_c`/`tmin_extreme_c`.
- **Precipitation semantics.** `PRECTOTCORR` is modelled bias-corrected
  precipitation. Daily `precip_mm` is that day's total; monthly/climatology
  `precip_mm_per_day` is a mean daily rate; monthly `precip_mm` is derived
  (rate × calendar days) and is an estimate, not an upstream total.
- **Not for site-specific decisions.** Do not use gridded reanalysis values for
  engineering, legal, safety, insurance, agricultural or medical decisions
  without local validation and appropriate professional advice.
- **No geocoding.** Callers supply `lat`/`lon`; use `maps`, `country-desk` or
  `time-desk` (or another place lookup) to resolve a place name first.
- **Attribution and licence.** NASA POWER data are provided freely by NASA
  (NASA Langley Research Center) for use with attribution; cite NASA POWER
  (https://power.larc.nasa.gov) and consult the POWER website for terms. This
  plugin's code is MIT.

## Privacy and disclosure

- Explicit calls perform HTTPS GET requests to `power.larc.nasa.gov` only, with
  User-Agent `Eva Climate Desk/0.1 (contact@example.invalid)` and a request
  timeout (`request_timeout_seconds`, 1–120 s, default 30).
- No API keys, accounts, cookies, telemetry, subprocesses, extra dependencies
  or local file writes. Nothing is cached or logged by the plugin.
- No requests are made by `climate_status`.

## Settings (`plugins.entries.climate-desk.settings`)

| Key | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `30` | Per-request timeout, clamped 1–120 |

Set with e.g. `eva config set --force plugins.entries.climate-desk.settings.request_timeout_seconds 45`.

## Tests

Offline only — fixtures under `tests/fixtures/` plus a fake fetcher or
monkeypatched `urllib.request.urlopen`; no test touches the network.

```bash
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/climate-desk/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `gzip`, `calendar`,
`datetime`, `urllib.parse`) on Linux, macOS, Windows, FreeBSD, NetBSD and
Adamantium; no compiled dependencies, no platform-specific code.
