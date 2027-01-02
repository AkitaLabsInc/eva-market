# water-quality-desk

Eva plugin `water-quality-desk` — surface-water monitoring stations and sample results
from the EPA/USGS Water Quality Portal (WQP). Keyless, read-only, no API key, no
database.

## Install

From Eva Market (when published) or from this checkout:

```bash
eva plugins install water-quality-desk --enable
# or, from a local clone:
eva plugins validate /path/to/plugins/water-quality-desk --require-sdk
cp -R plugins/water-quality-desk "$HERMES_HOME/plugins/water-quality-desk"
eva plugins enable water-quality-desk
```

Requires Eva / `hermes_sdk` >= 1.1.0. No Python dependencies beyond the standard
library.

## Tools (toolset `water-quality-desk`)

| Tool | Arguments | Returns |
|---|---|---|
| `water_quality_status` | none | `{ok, plugin, version, verified_at, checked_at, coverage, sources, limits, settings, caveats, disclaimers}`. No network. Verified formats/endpoints for WQP, why USGS OGC is not used, and the WQX 3.0 beta link. |
| `wq_search` | `lat`, `lon`, `radius_m` (1–25000, default 5000), optional `characteristic`, `limit` (1–25, default 10) | Nearby stations plus recent matching results: `{ok, fetched_at, source, query, station_count, retrieved, total_in_radius, truncated, stations, result_count, result_retrieved, result_truncated, results, result_query?, result_error?, note}`. With `characteristic`, also queries results for the nearest ≤3 stations. |
| `wq_stations` | `lat`, `lon`, `radius_m`, optional `characteristic`, `limit` | `{ok, fetched_at, source, query:{lat,lon,radius_m,characteristic,bbox,limit}, count, retrieved, total_in_radius, truncated, stations, note}`. Each station: `{site_id, name, organization, organization_name, lat, lon, county, state, url, type, provider, result_count, activity_count, distance_km}`. |
| `wq_results` | `site_id` (exact WQP id), optional `characteristic`, `start_date`, `end_date` (YYYY-MM-DD), `limit` | `{ok, fetched_at, source, site_id, query, count, retrieved, truncated, results, note}`. Each result: `{site_id, date, characteristic, value, unit, result_status, organization, provider, fraction, media, activity_type, detection_condition, qualifier, url}`. Newest first. |

Station coordinates are GeoJSON `[lon, lat]`; radius searches convert `lat/lon/radius_m`
to WQP's `bBox=west,south,east,north` and then filter with a Haversine distance so the
circle is accurate. `value` is the reported string (null when blank, e.g. Not Detected —
read `detection_condition`); units are as reported. WQP's Result CSV does not include
the station name, so `wq_results` carries `site_id` and a provider `url`; call
`wq_stations` if you need the name.

All handlers return a `hermes_sdk.ToolError` (`{message, details:{reason}}`) instead
of raising. Error reasons include `invalid_location`, `invalid_site_id`,
`invalid_characteristic`, `invalid_date`, `http`, `network`, `too_large` and
`bad_upstream_response`.

## CLI

```bash
eva water-quality status [--json]
eva water-quality stations --lat 38.90 --lon -77.05 --radius-m 5000 --characteristic Nitrate [--limit 10] [--json]
eva water-quality results --site-id USGS-01647595 --characteristic Nitrate --start-date 2020-01-01 --end-date 2020-12-31 [--limit 10] [--json]
eva water-quality search --lat 38.90 --lon -77.05 --radius-m 5000 --characteristic Nitrate [--limit 10] [--json]
```

Errors print `✗ …` and exit 1.

## Data source (live-verified 2027-01-02)

- Base: `https://www.waterqualitydata.us` (keyless; current guide at
  `/webservices_documentation/`; `/webservices` returned 404).
- **WQP retired JSON downloads.** `mimeType=json` returned **HTTP 406** on both Station
  and Result on 2027-01-02. Working formats:
  - Stations: `GET /data/Station/search?bBox=west,south,east,north&mimeType=geojson&zip=no`
    (optional `characteristicName=`) → `application/vnd.geo+json` FeatureCollection.
    Each feature has `geometry.coordinates = [lon, lat]` and properties including
    `MonitoringLocationIdentifier`, `MonitoringLocationName`, `OrganizationIdentifier`,
    `OrganizationFormalName`, `ProviderName`, `MonitoringLocationTypeName`, `siteUrl`,
    `activityCount`, `resultCount`, `StateName`, `CountyName`. Verified live: a small
    DC bbox (`-77.08,38.86,-77.00,38.93`) returned 284 features (~183 KB) without a
    characteristic and 30 with `characteristicName=Nitrate`.
  - Results: `GET /data/Result/search?siteid=<id>&mimeType=csv&zip=no&sorted=no`
    (optional `characteristicName=`, `startDateLo=MM-DD-YYYY`, `startDateHi=MM-DD-YYYY`)
    → `text/csv` with 63 columns. Verified live: `siteid=USGS-01647595`,
    `characteristicName=Nitrate`, `startDateLo=01-01-2020`, `startDateHi=12-31-2020`
    returned 2 data rows. Query date filters are **MM-DD-YYYY**, while
    `ActivityStartDate` values in the CSV are `YYYY-MM-DD` (e.g. `2020-12-07`).
    Multiple `siteid` values are semicolon-separated (`USGS-...;USGS-...`), which
    `wq_search` uses for its ≤3 nearest stations.
  - Controlled vocabulary: `GET /Codes/characteristicname?text=nitrate&mimeType=json`
    still returns JSON `{codes:[{value, providers}], recordCount?}` (used only for
    reference; not required by the tools).
- Coverage: United States — EPA and USGS Water Quality Portal contributors (400+
  state, tribal and local organizations). WQP does not contain every waterbody and
  coverage varies by location.
- **Legacy WQP serves WQX 2.2 profiles and excludes USGS data added after 2024-03-11.**
  The WQX 3.0 beta is at `https://waterqualitydata.us/beta/` (link-only here).
- USGS Water Data OGC API (`https://api.waterdata.usgs.gov/ogcapi/v0/collections`)
  listed 40 collections (continuous/daily, field-measurements, monitoring-locations,
  …) on 2027-01-02 but no discrete water-quality chemistry results collection, so it
  is not used.

## Settings

Set with `eva config set --force plugins.entries.water-quality-desk.settings.<key> <value>`.

| Setting | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 45 | Per-request timeout (clamped 5–120 s). WQP can be slow. |

Hard limits: `radius_m` ≤ 25000, `limit` ≤ 25, response body cap 8 MiB.

## Caveats

- WQP aggregates USGS, EPA and 400+ state/tribal/local organizations. Volunteer and
  agency data are often **unscreened** and not uniformly quality-assured; read
  `result_status`, `qualifier` and `detection_condition`.
- **Sampling dates vary widely** and can be decades old. Always report `date`; never
  present historical results as current conditions.
- **Not a drinking-water compliance tool.** Official EPA, state and local
  drinking-water advisories and beach/water-contact notices always prevail.
- Values/units are as reported; a blank value may mean "Not Detected" or "Present Below
  Quantification Limit" (see `detection_condition`).
- Station coordinates are contributor-reported; stations without valid geometry are
  skipped. WQP responses can be slow or large — narrow the radius or add
  characteristic/date filters if a query returns `too_large`.

## Disclosure

Read-only HTTPS `GET` requests with a timeout only to the fixed host
`www.waterqualitydata.us`; no API keys, credentials, files, cache, database, telemetry
or subprocesses. Tool arguments never contain URLs.

## Tests

Offline (fake fetcher and monkeypatched `urllib.request.urlopen`; no network):

```bash
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/water-quality-desk/tests -q
```

## Platform notes

Pure Python standard library (`csv`, `json`, `math`, `urllib`, `re`); no compiled
extensions. Works on NetBSD, FreeBSD, Linux, macOS and Windows wherever Eva runs.
