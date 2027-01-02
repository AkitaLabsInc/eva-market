# hazard-watch

Eva plugin `hazard-watch` — keyless public hazard feeds normalized into one shape, with
five tools and an `eva hazard` CLI. No API keys, storage, background polling or telemetry.

## Tools (toolset `hazard-watch`)

| Tool | What it does |
|---|---|
| `hazard_status` | Configured sources, collection names, settings and notes. No network. |
| `hazard_alerts` | `lat`, `lon`, optional `country` (`us`, `ca`, `all`): NWS active alerts for US points; ECCC GeoMet `weather-alerts` by bbox for Canada; both when `all`/omitted. |
| `hazard_flood` | `lat`, `lon`, optional `country` (`uk`, `ca`, `all`): UK Environment Agency flood warnings by lat/long/dist; ECCC GeoMet `hydrometric-stations` by bbox for Canada (monitoring stations, not warnings). |
| `hazard_quakes` | `lat`, `lon`, `radius_km`, `min_magnitude`, `days`: USGS FDSN event query. |
| `hazard_global` | `type` (`EQ`, `TC`, `FL`, `VO`, `WF`, `DR`, `all`; default `all`), `min_alert` (`Green`, `Orange`, `Red`; default `Orange`), `limit` (1–25, default 25), `days` (1–30, default 7): GDACS global disaster alerts. |

Every result is an envelope with `ok`, `fetched_at`, `count`, `errors`, and a normalized
list (`alerts`, `floods` or `quakes`; `hazard_global` returns `alerts`). Each item has:

`{source, id, title, severity, area, expires, url, coords?}`

- `severity` is canonicalized to `extreme`, `severe`, `moderate`, `minor` or `unknown`
  and results are ordered worst-first and deduplicated by `(source, id)`.
- Quake items also carry `magnitude` and `coords: {lat, lon, depth_km?}`.
- Hydrometric station items carry `coords` when GeoMet publishes a Point geometry.
- GDACS items use `source: "GDACS"`, map alert levels to severity
  (`Red` → `extreme`, `Orange` → `severe`, `Green` → `moderate`), set `area` from the
  affected `country`, `expires` from GDACS `todate`, and carry `coords` when GDACS
  publishes a Point geometry. `id` includes event type, event id and episode id.
- Items are capped by the `max_results` setting (default 50); `hazard_global` is capped
  at its own `limit` (max 25, enforced locally because GDACS may ignore `limit`).

## CLI

```
eva hazard status [--json]
eva hazard alerts --lat LAT --lon LON [--country us|ca|all] [--json]
eva hazard flood --lat LAT --lon LON [--country uk|ca|all] [--json]
eva hazard quakes --lat LAT --lon LON [--radius-km 100] [--min-magnitude 2.5] [--days 7] [--json]
eva hazard global [--type EQ|TC|FL|VO|WF|DR|all] [--min-alert Green|Orange|Red] [--limit 25] [--days 7] [--json]
```

CLI errors return exit status 1 with `Error: ...`; tool handlers return
`hermes_sdk.ToolError` (never raise it) on expected errors.

## Settings (`plugins.entries.hazard-watch.settings`)

| Key | Default | Purpose |
|---|---|---|
| `request_timeout_seconds` | 15 | Per-request HTTP timeout (1–120). |
| `max_results` | 50 | Cap per call after dedupe/sort (1–500). |
| `enabled_countries` | `us,ca` | Alert authorities used when `country` is `all`/omitted. |
| `enabled_flood_sources` | `uk,ca` | Flood feeds used when `country` is `all`/omitted. |
| `ca_alert_collection` | `weather-alerts` | ECCC GeoMet alert collection id (validated `[a-z0-9-]`). |
| `ca_hydrometric_collection` | `hydrometric-stations` | ECCC GeoMet hydrometric station collection id. |
| `ca_bbox_delta_degrees` | 0.25 | Half-width of the bbox built around the query point for ECCC. |
| `ea_flood_radius_km` | 25 | `dist=` radius for the Environment Agency flood endpoint. |

No API keys are needed or accepted by this plugin.

## Endpoints (verified January 2027)

- **US NWS**: `GET https://api.weather.gov/alerts/active?point={lat},{lon}` with
  `Accept: application/geo+json, application/json` and a descriptive `User-Agent`.
  GeoJSON `features[].properties` → `severity`, `headline`/`event`, `areaDesc`,
  `expires`/`ends`, `web`/`@id`. Non-`actual` status entries (for example test or draft)
  are excluded and counted in `excluded_inactive`. US coverage only; NWS returns HTTP 400
  for points outside its coverage.
- **UK Environment Agency flood-monitoring API**:
  `GET https://environment.data.gov.uk/flood-monitoring/id/floods?lat={lat}&long={lon}&dist={km}`.
  Returns `items[]` with `severityLevel` 1–4; level 4 ("Warning no longer in force") is
  excluded and counted. Level mapping: 1 → `severe`, 2 → `moderate`, 3 → `minor`.
  The EA does not publish an expiry in this feed, so `expires` is `null`. England only.
- **USGS earthquakes**:
  `GET https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&latitude=...&longitude=...&maxradiuskm=...&minmagnitude=...&starttime=...&orderby=time&eventtype=earthquake&limit=...`.
  `starttime` is computed from the clock and the `days` argument. Severity is derived
  from magnitude: ≥7 `extreme`, ≥6 `severe`, ≥4.5 `moderate`, otherwise `minor`.
- **ECCC GeoMet OGC API**: collection list at
  `https://api.weather.gc.ca/collections?lang=en&f=json`. Verified collection ids:
  `weather-alerts` (properties: `alert_type`, `alert_name_en`, `feature_name_en`,
  `province`, `status_en`, `expiration_datetime`, `event_end_datetime`) and
  `hydrometric-stations` (properties: `STATION_NAME`, `STATION_NUMBER`,
  `PROV_TERR_STATE_LOC`, `STATUS_EN`, Point geometry). Both are queried via
  `GET /collections/{collection}/items?f=json&bbox=minlon,minlat,maxlon,maxlat&limit=N&lang=en`
  with a small bbox around the requested point (`ca_bbox_delta_degrees`). Ended/cancelled
  alerts and discontinued stations are excluded. ECCC publishes no CAP severity;
  normalized severity is derived from `alert_type` (warning → `severe`, watch →
  `moderate`, advisory/statement → `minor`).
- **GDACS global disaster alerts**: `GET
  https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH?fromDate=YYYY-MM-DD&toDate=YYYY-MM-DD&alertlevel=Orange;Red&eventlist=EQ,TC,FL,VO,WF,DR&limit=N`
  (verified live 2027-01-02; GeoJSON `FeatureCollection`). Date window is computed from
  the clock and `days`. `alertlevel` is semicolon-separated and includes `min_alert` and
  worse; `eventlist` is comma-separated. `features[].properties` → `eventtype`, `eventid`,
  `episodeid`, `name`, `alertlevel`/`episodealertlevel`, `country`, `fromdate`, `todate`,
  `url.report`/`url.details`; `geometry` is usually a Point `[lon, lat]`. GDACS ignored
  `limit` on checks (returned up to ~100 features), so results are filtered and capped
  locally (`limit` ≤ 25). Non-http(s) report URLs fall back to a constructed
  `gdacs.org/report.aspx` link. Coverage is global; alert levels are model-derived
  estimates.

If an upstream fails while another succeeds, the response still returns the successful
items plus an `errors` entry naming the failed source. A `ToolError` is returned only when
every queried source fails. There is no caching or persistent state; responses are live
per call — avoid aggressive polling of these public services.

## Data sources and licences

- NWS data: US National Weather Service / NOAA (US Government; NWS API usage guidelines apply).
- Environment Agency flood-monitoring API: Open Government Licence v3; attribution:
  "this uses Environment Agency flood and river level data from the real-time data API (Beta)".
- USGS earthquake data: US Geological Survey (US Government public data).
- ECCC GeoMet: Environment and Climate Change Canada, Open Government Licence – Canada.
- GDACS: Global Disaster Alert and Coordination System (European Commission JRC and UN
  OCHA); public API data with attribution to GDACS.
- Plugin code: MIT (see `LICENSE`). No government logos are used or bundled.

## Development and tests (offline)

Tests inject a fake JSON fetcher into `HazardStore` or monkeypatch `urllib.request.urlopen`;
no network is used.

```
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/hazard-watch/tests -q
```

## Limitations

- Informational only: these are public feeds and may lag, omit updates or be down. They
  are not official advice and must not be the only source for life-safety decisions;
  follow local emergency officials.
- NWS covers the US only, EA covers England only, ECCC covers Canada; USGS and GDACS are global.
- ECCC hydrometric entries are nearby monitoring stations, not flood warnings.
- Derived/mapped severities (ECCC alert type, USGS magnitude, GDACS alert level) are this
  plugin's normalization, not ratings published by those agencies.
- GDACS is an event-level global alerting model, not a local warning service; check NWS,
  ECCC or local authorities for point-specific instructions.
