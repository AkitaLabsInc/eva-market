# Reef Watch

Eva plugin `reef-watch` — NOAA Coral Reef Watch satellite coral bleaching heat stress through the keyless NOAA CoastWatch ERDDAP service. Four tools (`reef_status`, `reef_point`, `reef_sst`, `reef_legend`) and the `eva reef` CLI.

Informational only. Satellite-derived heat stress at ~5 km resolution is not a field survey, does not confirm coral bleaching, and is unofficial for navigation.

## Install

From Eva Market (once the catalog entry is published):

```bash
eva plugins install reef-watch --enable
```

For a local checkout, copy the plugin directory into `$HERMES_HOME/plugins/reef-watch` (without `tests/` and `__pycache__`) and enable it with `eva plugins enable reef-watch`.

## Tools (toolset `reef-watch`)

| Tool | Arguments | Returns |
|---|---|---|
| `reef_status` | none | Offline source metadata: ERDDAP datasets/variables, grid resolution and ranges, time coverage, verified-live notes, limits, links and caveats. No network call. |
| `reef_point` | `lat` (-90..90), `lon` (-180..180) | Latest Bleaching Alert Area at the nearest 0.05° cell: `{ok, fetched_at, source, dataset, variable, lat, lon, grid_lat, grid_lon, grid_resolution_degrees, grid_note, time, bleaching_alert_area, label, known, mask, pixel, data_available, units, source_url, dataset_url, info_url, attribution, caveat, note}`. |
| `reef_sst` | `lat` (-90..90), `lon` (-180..180) | Latest daily SST anomaly at the nearest 0.05° cell: `{ok, fetched_at, source, dataset, variable, lat, lon, grid_lat, grid_lon, grid_resolution_degrees, grid_note, time, sst_anomaly_c, units, mask, pixel, data_available, source_url, dataset_url, info_url, attribution, caveat, note}`. |
| `reef_legend` | none | Static Bleaching Alert Area numeric category map (0–4), fill value, mask codes (0/1/2/4), unknown-value handling, NOAA's December 2023 extended threshold table (context) and links. No network call. |

Handlers return a `hermes_sdk.ToolError` (never raise) with `details.reason` on failure: `invalid_arguments`, `network`, `http`, `too_large`, `bad_upstream_response`, `error`.

### Value mapping in `reef_point`

The ERDDAP dataset `noaacrwbaa7dDaily` publishes `bleaching_alert_area` as a Byte with `valid_min 0`, `valid_max 4` and this metadata comment:

| Value | Label | Potential bleaching/mortality (NOAA wording) |
|---|---|---|
| 0 | No Stress | No Bleaching |
| 1 | Bleaching Watch | — |
| 2 | Bleaching Warning | Risk of Possible Bleaching |
| 3 | Bleaching Alert Level 1 | Risk of Reef-Wide Bleaching |
| 4 | Bleaching Alert Level 2 | Risk of Reef-Wide Bleaching with Mortality of Heat-Sensitive Corals |

- Values outside 0–4 are returned as `bleaching_alert_area: <n>`, `known: false`, `label: "Unknown BAA value (<n>)"`; no category is guessed.
- Fill value 251 unsigned (−5 signed) is returned by ERDDAP as JSON `null`.
- `mask` flag values: `0` valid-water, `1` land, `2` missing, `4` ice. For land/ice/missing pixels, `reef_point` returns `bleaching_alert_area: null`, `label: null`, `data_available: false` and `pixel: "land"|"ice"|"missing"`. `reef_sst` behaves the same for `sst_anomaly_c`.
- Coordinates are snapped to the nearest valid 0.05° cell center; both the requested `lat`/`lon` and the `grid_lat`/`grid_lon` are returned.

**Note on NOAA's updated scale.** NOAA Coral Reef Watch's Bleaching Alert Area product page (updated December 2023) defines extended Bleaching Alert Levels 3–5 using HotSpot/DHW thresholds. However, the ERDDAP dataset's metadata and a live global subsample on 2027-01-02 still publish only numeric 0–4 with the original labels above. This plugin maps only the dataset's published 0–4 values and marks anything above 4 unknown; `reef_legend` includes NOAA's full 2023 table for context.

## CLI

```bash
eva reef status [--json]
eva reef point --lat 18.4655 --lon -66.1057 [--json]
eva reef sst --lat 18.4655 --lon -66.1057 [--json]
eva reef legend [--json]
```

Errors print `✗ …` and exit with status 1.

## Data sources (verified live 2027-01-02)

Base: `https://coastwatch.noaa.gov/erddap` (keyless). Both datasets use the ERDDAP griddap query form

```
/griddap/<dataset>.json?<variable>[last][(lat)][(lon)],mask[last][(lat)][(lon)]
```

returning `{"table": {"columnNames": [...], "columnTypes": [...], "columnUnits": [...], "rows": [[...]]}}`.

- **`noaacrwbaa7dDaily`** — NOAA Coral Reef Watch Daily Global 5km Satellite Bleaching Alert Area 7-day Maximum Composite (product v3.1). Variable `bleaching_alert_area`, plus `mask`. Timestamps are the reference time of the ending day of the 7-day period. Live on 2027-01-02: 15,251 time steps, `1985-03-31T12:00:00Z` → `2026-12-31T12:00:00Z`; latest step returned `2026-12-31T12:00:00Z`. Point checks: San Juan `18.4655, -66.1057` → grid `18.475, -66.125`, value `0`; Florida Keys `24.555, -81.78` → grid `24.575, -81.775`, value `0`. A strided global latest subsample (2,592 cells) contained only values 0–4.
- **`noaacrwsstanomalyDaily`** — Sea Surface Temperature Anomaly, NOAA Coral Reef Watch Daily Global 5km Satellite SST Anomaly, 1985-present, Daily. Variable `sea_surface_temperature_anomaly` (degree_C, valid −15..15, fill −327.68), plus `mask`. Live on 2027-01-02: 15,340 time steps, `1985-01-01T12:00:00Z` → `2026-12-31T12:00:00Z`. San Juan grid cell `18.475, -66.125` returned `1.64` degree_C on 2026-12-31T12:00:00Z.
- **Grid:** 0.05° (~5 km at the equator), `latitude -89.975..89.975` (3,600 points, stored descending), `longitude -179.975..179.975` (7,200 points, −180..180 convention, not 0..360). A query at an exact grid center returns one row; the plugin computes the nearest center.
- Dataset pages: <https://coastwatch.noaa.gov/erddap/griddap/noaacrwbaa7dDaily.html>, <https://coastwatch.noaa.gov/erddap/griddap/noaacrwsstanomalyDaily.html>. Product docs: <https://coralreefwatch.noaa.gov/product/5km/index.php>. Methodology: <https://coralreefwatch.noaa.gov/product/5km/methodology.php>. Extended BAA scale: <https://coralreefwatch.noaa.gov/product/5km/index_5km_baa-max-7d.php>.

## Settings (`plugins.entries.reef-watch.settings`)

| Key | Type | Default | Notes |
|---|---|---|---|
| `request_timeout_seconds` | int | 25 | Per-request HTTP timeout, 1–120 seconds. |

Set with `eva config set --force plugins.entries.reef-watch.settings.request_timeout_seconds 30`.

## Caveats

- **Heat stress is not confirmed bleaching.** Bleaching Alert Area is a satellite-derived 7-day maximum composite of NOAA CRW daily 5 km heat stress, not a field survey or observation that corals are bleaching.
- **Local reef conditions may differ.** The value describes a ~5 km grid cell; depth, currents, species composition and weather can make actual reef conditions different. Use in-water monitoring and local reef management for ground truth.
- **Data lag.** The daily product is not real-time; on 2027-01-02 the latest timestamp was `2026-12-31T12:00:00Z`.
- **Unofficial for navigation.** Not for marine safety or navigation decisions; use official NOAA and maritime sources.
- **Citizen reporting is separate.** CoralWatch (<https://coralwatch.org/>) is cited as link-only; this plugin does not collect or submit observations.
- **Scale caveat.** NOAA's 2023 product page extends Bleaching Alert Levels to 3–5; this plugin decodes the ERDDAP dataset's published 0–4 values and labels anything else unknown.

## Privacy, transport and disclosure

- Production transport is Python standard library `urllib` only: HTTPS GET to `coastwatch.noaa.gov`, quoted ERDDAP query expressions, default 25 s timeout, 8 MiB response cap, descriptive `User-Agent` (`EvaReefWatch/0.1`).
- Keyless public API; no secrets, credentials or personal data. Tool arguments are only latitude/longitude.
- No cache, no files written, no telemetry, no subprocesses, no background polling, no extra dependencies. Each data tool call fetches live.
- Attribution: NOAA Coral Reef Watch Program (NOAA/NESDIS/STAR) via NOAA CoastWatch ERDDAP. Plugin code MIT (Akita Labs). No government logos bundled.
- Safety scan note: the plugin contains no `subprocess`, `shell`, `eval` or dynamic network targets; all requests go to fixed HTTPS ERDDAP dataset URLs with numeric grid coordinates and validated lat/lon ranges.

## Tests (offline)

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/reef-watch/tests -q
```

Tests inject a fake fetcher / monkeypatch `urllib.request.urlopen` and never hit the network. They cover grid snapping, query encoding, table parsing, value/mask mapping, unknown values, errors, ToolError returns, CLI formatting/exit codes and manifest/tool/CLI registration.

## Platform notes

Pure Python standard library; no OS-specific code or optional dependencies. Works on NetBSD, FreeBSD/Adamantium, Linux, macOS and Windows wherever Eva runs.
