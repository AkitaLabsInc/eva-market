# city-services

Eva plugin `city-services` — multi-city municipal data beyond Open311: recent 311 service
requests and residential waste collection schedules for a small, live-verified set of
cities. Toolset: `city-services`.

## Install

```bash
eva plugins install city-services --enable
```

No API keys or accounts are needed. The plugin makes read-only HTTPS GET requests with a
timeout to a fixed set of public open-data hosts and stores nothing locally.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `city_status` | none | `{ok, plugin, version, verified_at, checked_at, capabilities, cities, settings, notes}`. No network. `cities` holds per-city 311/waste status, datasets, verified fields and freshness notes. |
| `city_311` | `city` (required; `nyc`, `vancouver`, or `toronto` which returns an honest `unavailable` ToolError), `query?`, `days` 1–30 (default 7), `limit` 1–25 (default 15) | `{ok, fetched_at, city, label, source, days, since, query, count, retrieved, latest_created?, total?, records, dataset_url, note}`. Records: `{city, id, type, descriptor, status, created, address, area, url, lat, lon}`; Vancouver has `id: null` because the dataset publishes no request/case id. |
| `city_waste` | `city` (required; `toronto` or `calgary`), `query?`, `limit` 1–25 (default 25) | `{ok, fetched_at, city, label, source, mode?, query, count, retrieved, records, dataset_url, note}`. Records: `{city, address, area, collection_type, date, day, source}` (+ `zone` for Toronto areas, `community`/`quadrant`/`season`/`season_start`/`season_end` for Calgary). |

Tool errors are returned as `ToolError` values (`reason` details: `unknown_city`,
`unavailable`, `invalid_city`, `query_required`, `invalid_query`, `http`, `network`,
`too_large`, `bad_upstream_response`, `upstream_error`); handlers never raise.

## CLI

The 311 subcommand is spelled `requests` because the Eva SDK rejects all-digit CLI command
words such as `311` (`str.isidentifier()` is false).

```bash
eva city status [--json]
eva city requests --city nyc|vancouver|toronto [--query TEXT] [--days N] [--limit N] [--json]
eva city waste --city toronto|calgary [--query TEXT] [--limit N] [--json]
```

CLI errors print `✗ …` and exit 1. `city_waste` Toronto: `--query Tuesday1` returns dated
schedule rows for that calendar area; `--query Tuesday` returns all Tuesday areas; no query
or an address-like query returns the area-level schedule with a note.

## Coverage (live-checked 2027-01-02)

| City | Capability | Status | Dataset / endpoint | Caveats |
|---|---|---|---|---|
| `nyc` | 311 | verified | Socrata `https://data.cityofnewyork.us/resource/erm2-nwe9.json` — `$where` (`created_date >= now-days`, optional `upper(...) like` on complaint/descriptor/address/borough), `$order=created_date DESC`, `$limit`, `$select`. | Newest row at check was dated 2027-01-01. Feeds can lag; descriptor `N/A` and invalid coordinates are normalised to null. |
| `vancouver` | 311 | verified | OpenDataSoft v2.1 `https://opendata.vancouver.ca/api/explore/v2.1/catalog/datasets/3-1-1-service-requests/records` — `where=service_request_open_timestamp >= date'YYYY-MM-DD' [and search("text")]`, `order_by`, `limit`. | Dataset publishes **no request/case id**, so `id` is null; `department` maps to `descriptor`, `local_area` to `area`. |
| `toronto` | 311 | unavailable | `311-service-requests-customer-initiated` publishes annual ZIP downloads only (no datastore); `311-open311-api-calls-for-service-requests` was retired 2021-12-05. | `city_311` returns a `ToolError` (`unavailable`); no endpoint is invented. |
| `toronto` | waste | verified, area-level | CKAN `package_show?id=solid-waste-pickup-schedule` selects the latest active `pickup-schedule-YYYY` datastore resource; `datastore_search` returns `Calendar`, `WeekStarting`, `GreenBin`, `Garbage`, `Recycling`, `YardWaste`, `ChristmasTree`. ArcGIS `cot_geospatial21/FeatureServer/3/query` lists the collection areas (51 polygons, 9 `AREA_NAME` labels at check). | Live check: latest active resource was `pickup-schedule-2026` (418 rows, dates 2026-01-01..2026-12-31, dataset modified 2026-11-23); **no 2027 resource was published** as of 2027-01-02. Schedules are by calendar area (`Tuesday1`..`Friday2`), **not by address** — address queries return the area-level schedule with a note. Stream cells hold `T/W/R/F` day codes or `0` (no collection). |
| `calgary` | waste | verified | Socrata `https://data.calgary.ca/resource/jq4t-b745.json` — `$where=upper(address) like '%Q%' or upper(community) like '%Q%'`, `$order=address ASC`, `$limit`, `$select`. | `query` is required (address or community substring). Publishes `commodity` Black/Blue/Green → `garbage`/`recycling`/`organics` with `collection_day_winter`/`collection_day_summer` and season start/end; **no per-date schedule**, so `date` is null. Holiday shifts are not reflected. |

All NYC/Vancouver/Toronto/Calgary records carry the publisher's fields; treat results as
informational, not official municipal advice, and confirm collection days with the city.

## Data sources and disclosure

- Read-only HTTPS GET requests with a configurable timeout (`request_timeout_seconds`).
- Fixed hosts only: `data.cityofnewyork.us`, `opendata.vancouver.ca`,
  `ckan0.cf.opendata.inter.prod-toronto.ca`, `gis.toronto.ca`, `data.calgary.ca`.
- Tool arguments never contain URLs; no SSRF surface.
- No API keys, credentials, files, database, cache, telemetry or subprocesses.
- Public feeds may lag or change shape; unexpected responses map to `ToolError` rather than
  guessed data.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout (1–120 s) for open-data calls. |

Set with `eva config set --force plugins.entries.city-services.settings.request_timeout_seconds 15`.

## Tests

Run from the Eva checkout (offline; injectable fetcher + monkeypatched `urlopen`):

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/city-services/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `datetime`) — works on NetBSD, FreeBSD,
Linux and macOS with no extra dependencies. No `platforms:` restriction is declared.
