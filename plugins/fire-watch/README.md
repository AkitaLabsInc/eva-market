# fire-watch

Eva plugin `fire-watch` — active wildfires from keyless official sources (NIFC
WFIGS in the United States, BC Wildfire Service in British Columbia) plus
optional NASA FIRMS satellite hotspot detections.

Informational only. For evacuation orders, closures and life-safety decisions
follow local emergency officials and the official wildfire agencies. Satellite
detections are thermal hotspots, **not** official fire perimeters.

## Install

From the Eva Market listing (once published):

```bash
eva plugins install fire-watch --enable
```

For a local checkout of this monorepo:

```bash
eva plugins validate /path/to/eva-market/plugins/fire-watch --require-sdk
```

No API key is needed for NIFC or BC. NASA FIRMS needs a free `MAP_KEY`.

## NASA FIRMS MAP_KEY setup

1. Request a free `MAP_KEY` at <https://firms.modaps.eosdis.nasa.gov/api/map_key/>
   (enter an email address; FIRMS emails the key).
2. Give it to Eva in one of two ways:
   - **Profile secret (recommended):** add `FIRMS_MAP_KEY=<your key>` to the
     profile `.env` (declared as `optional_env` `FIRMS_MAP_KEY`), or
   - **Plugin setting:** `eva config set --force plugins.entries.fire-watch.settings.firms_map_key "<your key>"`.

A non-empty `firms_map_key` setting takes precedence over `FIRMS_MAP_KEY`.
Missing keys degrade honestly: `fire_status` reports
`sources.nasa.configured: false` and key_source `"none"`; official NIFC/BC
tools keep working; `fire_active --source all` skips NASA with a note; a
request that *only* needs NASA (`fire_firms`, `fire_active --source nasa`)
returns a `ToolError` with `details.reason == "missing_key"`.

The key is sent only in the URL path to `firms.modaps.eosdis.nasa.gov` (that is
how the FIRMS area API is shaped), is never included in results or status
output, and is never echoed in error messages. The key never appears in logs
written by this plugin (the plugin writes no logs or files).

## Tools (`toolset: fire-watch`)

| Tool | Arguments | Returns |
|---|---|---|
| `fire_status` | none | Source configuration (NIFC/BC configured, NASA key configured + key_source only), live-verification notes (2027-01-02), limits, settings and caveats. Offline metadata; no network call. Never exposes the key. |
| `fire_active` | `source`: `nifc` \| `bc` \| `nasa` \| `all` (default `all`); optional `lat`, `lon`, `radius_km` (1-1000, default 50); `limit` 1-50 (default 50) | `{ok, fetched_at, source, sources_requested, sources_succeeded, count, total_before_limit, by_source, fires, errors, skipped, source_meta, query, attribution, note}`. Each fire: `{source, kind, id, name, lat, lon, brightness, confidence, frp, area_acres, area_ha, containment_percent, status, status_derived, discovered_at, updated_at, url, ...}`. |
| `fire_firms` | `dataset`: `VIIRS_SNPP_NRT` (default) \| `MODIS_NRT`; `bbox` `"west,south,east,north"` OR `lat`+`lon` (+ optional `radius_km`); `days` 1-5 (default 1); `limit` 1-200 (default 100) | `{ok, fetched_at, source, dataset, count, total_detections, limit, truncated, detections, query, source_meta, source_url, attribution, note}`. Each detection is the `kind: "satellite_detection"` shape above with `brightness` (K), `confidence` (VIIRS `L`/`N`/`H` or MODIS 0-100), `frp` (MW), `discovered_at` (UTC), `dataset`, `satellite`, `instrument`, `daynight`. |

### `fire_active` source behaviour

- **`nifc`** — ArcGIS REST query on `WFIGS_Incident_Locations_Current`
  layer 0 (`where=IncidentTypeCategory='WF'`, prescribed `RX` excluded,
  `returnGeometry=false`, result record cap 500). Attributes normalized:
  `IncidentName`, `IncidentSize` (acres), `PercentContained`,
  `FireDiscoveryDateTime`, `ModifiedOnDateTime_dt`, `FireOutDateTime`,
  `ContainmentDateTime`, `InitialLatitude`/`InitialLongitude`, `POOState`,
  `POOCounty`, `IrwinID`, `UniqueFireIdentifier`.
  `status` is **derived** (`out` if `FireOutDateTime`, `contained` if
  `ContainmentDateTime` or 100% contained, otherwise `active`) and flagged
  `status_derived: true`; `area_acres` is published, `area_ha` is derived
  (`× 0.40468564224`).
- **`bc`** — DataBC WFS 2.0 `GetFeature` on
  `WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP` with
  `outputFormat=application/json`, `srsName=EPSG:4326` and server-side
  `CQL_FILTER=FIRE_STATUS<>'Out'` (cap 500 features). `CURRENT_SIZE` is
  hectares (`area_ha` published, `area_acres` derived `× 2.471053814671653`);
  `status` is the published `FIRE_STATUS` (e.g. `Active`, `Being Held`,
  `Under Control`, `Contained`); `url` is kept only for HTTPS
  `wildfiresituation.nrs.gov.bc.ca` links; the layer has no percent
  containment (`containment_percent: null`).
- **`nasa`** — NASA FIRMS area CSV, always `VIIRS_SNPP_NRT`, 1 day, using a
  bounding box converted from `lat`/`lon`/`radius_km`. Requires both a MAP_KEY
  and `lat`/`lon`; a single-source `source=nasa` call without either returns a
  `ToolError` (`missing_key` / `invalid_arguments`). Under `source=all`, NASA
  is skipped with an entry in `skipped` when the key or location is missing.
- **Filtering/order:** with `lat`+`lon`, every record (official and satellite)
  is filtered to `radius_km` great-circle distance; results are sorted by
  `discovered_at` newest first, then limited. `total_before_limit` reports the
  pre-limit count; `by_source` counts returned records.

### `fire_firms` bounding boxes

Provide `bbox` as four comma-separated decimal degrees in FIRMS order
`west,south,east,north` (example: `-80,43,-79,44`) OR `lat`+`lon` with optional
`radius_km`. The radius-to-bbox conversion is an approximate square:
`Δlat = radius_km / 110.574`; `Δlon = radius_km / (111.320 × cos(lat))`,
clamped at ±90/±180 (no antimeridian crossing; boxes crossing 180° are
rejected). `fire_firms` does not take a country parameter: FIRMS's
`/api/country/csv/...` endpoint returned HTTP 400 `Invalid API call.` on
2027-01-02 and the API docs mark country "Feature currently not available".
Use a bounding box (e.g. a country's extent) instead.

Every handler returns a `hermes_sdk.ToolError` (never raises) with
`details.reason` on failure: `missing_key`, `invalid_key`, `invalid_arguments`,
`network`, `http`, `too_large`, `bad_upstream_response`, `upstream` or `error`.

## CLI (`eva fire …`)

```bash
eva fire status [--json]
eva fire active [--source nifc|bc|nasa|all] [--lat LAT --lon LON]
                 [--radius-km KM] [--limit N] [--json]
eva fire firms [--dataset VIIRS_SNPP_NRT|MODIS_NRT]
                [--bbox W,S,E,N | --lat LAT --lon LON [--radius-km KM]]
                [--days N] [--limit N] [--json]
```

Text output by default, JSON with `--json`. Errors print `✗ …` and exit 1.
The CLI root is `fire` (no conflict with a built-in or market plugin command
was found statically on 2027-01-02). `--radius-km` only makes sense with
`--lat`/`--lon`.

## Data sources (verified live 2027-01-02)

- **NIFC WFIGS** — `https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Incident_Locations_Current/FeatureServer/0`
  - Layer 0 `Incidents` (point geometry, 97 fields), public without a token.
    `where=IncidentTypeCategory='WF'` returned **110** wildfire rows of 513
    current rows (403 `RX` prescribed fires); `returnCountOnly=true` also
    verified. **78 of the 110 WF rows had `InitialLatitude`/`InitialLongitude`
    null but a valid point geometry**, so the plugin queries with
    `returnGeometry=true&outSR=4326` and `f=json`, using the published
    `InitialLatitude`/`InitialLongitude` when present and otherwise the 4326
    point geometry `{x: lon, y: lat}` (all 110 WF rows normalized on
    2027-01-02; `source_meta.nifc.geometry_fallback` reports how many used the
    fallback). `f=geojson` was also probed and returns GeoJSON.
  - `WFIGS_Interagency_Perimeters_Current` layer 0 (`Perimeters`, polygon,
    119 fields) is public with **15** current perimeter features; it is not
    queried by this plugin (incidents carry the normalized attributes above).
  - The older names `Current_WildlandFire_Perimeters` and
    `Current_WildlandFire_Locations` returned HTTP 200 with an embedded
    `{"error":{"code":499,"message":"Token Required"}}` on 2027-01-02 — use
    the `WFIGS_*_Current` services above. Layer `maxRecordCount` is 2000.
- **BC Wildfire Service** — `https://openmaps.gov.bc.ca/geo/pub/WHSE_LAND_AND_NATURAL_RESOURCE.PROT_CURRENT_FIRE_PNTS_SP/ows`
  - WFS 2.0 `GetFeature`, `outputFormat=application/json`, `srsName=EPSG:4326`,
    `CQL_FILTER=FIRE_STATUS<>'Out'` returned **4** current non-Out features
    (all `Under Control`) on 2027-01-02; `resultType=hits` on the unfiltered
    layer reported **1,482** current-season points. Feature properties include
    `FIRE_NUMBER`, `FIRE_STATUS`, `IGNITION_DATE`, `CURRENT_SIZE` (ha),
    `LATITUDE`, `LONGITUDE`, `INCIDENT_NAME`, `FIRE_URL`, `FIRE_CAUSE`,
    `RESPONSE_TYPE_DESC`, `FIRE_OF_NOTE_IND`. The `count=500` cap and
    `numberMatched`/`numberReturned` are read; `truncated` is reported.
- **NASA FIRMS** — API v4.3.2 docs at
  <https://firms.modaps.eosdis.nasa.gov/api/area/> verified:
  `/api/area/csv/[MAP_KEY]/[SOURCE]/[west,south,east,north]/[DAY_RANGE]`
  (and optional `/[DATE]`), `DAY_RANGE` 1-5, sources include
  `VIIRS_SNPP_NRT` and `MODIS_NRT`. Without/with an invalid key the endpoint
  answered HTTP **400** text `Invalid MAP_KEY.`; `/api/country/csv/...`
  answered HTTP **400** `Invalid API call.`; the docs page marks country
  "Feature currently not available". `mapkey_status` with an invalid key
  returned HTTP 403. **Authenticated CSV rows were not live-probed without a
  key**; columns follow the published VIIRS/MODIS attribute tables
  (`latitude,longitude,bright_ti4...,acq_date,acq_time,confidence,frp` for
  VIIRS; `latitude,longitude,brightness,...,confidence,frp` for MODIS).
  Normalization handles both header sets.
- **EFFIS** — probed `https://maps.effis.emergency.copernicus.eu/effis`
  (MapServer CGI message), `/arcgis/rest/services` (HTTP 404) and
  `/effis/rest/services` (MapServer error). No simple keyless JSON/ArcGIS
  endpoint verified; **link-only, not implemented**.

## Disclosure

- **Network:** fixed HTTPS endpoints on `services3.arcgis.com` /
  `openmaps.gov.bc.ca` / `openmap.gov.bc.ca` (NIFC and BC) and
  `firms.modaps.eosdis.nasa.gov` (FIRMS) only. URLs are built from constants
  plus validated/urlencoded parameters; no tool argument is fetched as a URL.
  `FIRE_URL` values from BC are passed through an HTTPS host allowlist
  (`wildfiresituation.nrs.gov.bc.ca`) before being returned.
- **Transport:** Python standard library `urllib.request` only, 20-second
  default timeout (configurable 1-120 s), descriptive `User-Agent`
  (`EvaFireWatch/0.1`), 8 MiB response cap. No extra dependencies.
- **Secrets:** optional `firms_map_key` / `FIRMS_MAP_KEY` only; never echoed,
  never in status/results/errors, and request URLs/upstream bodies are never
  included in error messages. No key is written to disk by the plugin.
- **No telemetry, no subprocesses, no files, no cache, no personal data.**
  Nothing is stored; every call fetches live.
- **Settings:** `plugins.entries.fire-watch.settings.firms_map_key` (secret,
  default empty, env `FIRMS_MAP_KEY`) and
  `plugins.entries.fire-watch.settings.request_timeout_seconds` (default 20,
  1-120). Set the timeout with
  `eva config set --force plugins.entries.fire-watch.settings.request_timeout_seconds 30`.

## Caveats

- **Satellite detections ≠ official perimeters.** NASA FIRMS rows are thermal
  anomalies/hotspots with no names, perimeters, containment or evacuation
  status. False positives occur (industrial heat, flares, agricultural burns);
  always confirm with official incident sources. Never present FIRMS rows as
  confirmed fires or perimeters.
- **Evacuation information only from officials.** This plugin carries no
  evacuation orders, alerts or shelter data. Direct users to local emergency
  management and wildfire agencies for life-safety decisions.
- **Current lists can include older incidents.** NIFC `Current` includes
  year-round fires not yet declared out and BC's layer includes the current
  season's non-Out fires (e.g. `Under Control`); check `discovered_at`,
  `updated_at` and `status`.
- **Derived fields are labelled.** NIFC `status` is derived and
  `status_derived: true`; cross-unit area conversions and the radius-to-bbox
  square approximation are derived, not agency values. Report published values
  (acres for NIFC, hectares for BC) as published.
- **Caps and truncation.** NIFC and BC each return at most 500 source rows per
  call; `truncated` flags capped source responses. `fire_active` caps at 50
  returned fires, `fire_firms` at 200; `total_before_limit` /
  `total_detections` tell you what was cut. FIRMS responses over 8 MiB raise
  `too_large` — narrow the bbox or lower `days`.
- **Rate limits and freshness.** Feeds refresh on agency schedules; avoid tight
  loops and respect agency usage policies. No cache or polling is performed.
- **No personal data.** Tools take only coordinates/radius/source/limits;
  nothing user-specific is collected or stored.

## Tests

Offline suite (injected fake fetcher and monkeypatched `urllib.request.urlopen`;
no network, no real MAP_KEY):

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/fire-watch/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `csv`, `json`, `math`, `datetime`)
plus the Eva `hermes_sdk`/pydantic runtime already present in Eva. Works on
NetBSD, FreeBSD, Linux, macOS and Windows; no platform-specific code or
compiled dependencies.
