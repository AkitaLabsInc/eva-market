# niagara-region-desk

Eva plugin `niagara-region-desk` (toolset `niagara-region`) — Niagara Region Transit
(static GTFS + GTFS-Realtime), waste-collection guide cycles, Niagara Open Data
(CKAN) and Region news. See `plugin.yaml` for the manifest.

## Sources (live-verified 2027-01-02)

| Source | URL | Verification |
| --- | --- | --- |
| Static GTFS | `http://68.71.24.110/gtfs/GTFSExport.zip` | HTTP 200 `application/zip`, 8,464,175 bytes; parsed **99 routes, 1,892 stops, 21,035 trips** |
| Static GTFS mirror | `https://maps.niagararegion.ca/googletransit/NiagaraRegionTransit.zip` | Connection reset on 2027-01-02 — tried only if the primary fails |
| Vehicle positions | `https://gtfs.niagaratransit.ca/vehiclepositions` | HTTP 200 protobuf, 5,060 bytes; **93 entities decoded** (lat/lon, vehicle id, route id, timestamp) |
| Trip updates | `https://gtfs.niagaratransit.ca/tripupdates` | HTTP 200, 32,992 bytes — health-only (bytes + entity count) |
| Alerts | `https://gtfs.niagaratransit.ca/alerts` | HTTP 200, 15 bytes (header only, 0 entities) — health-only |
| Open Data CKAN | `https://niagaraopendata.ca/api/3/action/package_search` | HTTP 200 JSON; `organization:niagara-region` → 99 datasets |
| Waste finder | `https://www.niagararegion.ca/garbage-and-organics/residential-waste-collection/find-your-collection-day/` | HTTP 200 with the JS ReCollect widget (`assets.ca.recollect.net/api/widget.js`, area `NiagaraRegionON`) — no clean keyless address endpoint, hence guide-based waste results |
| 2027 Waste Guide | `https://www.niagararegion.ca/media/fp4j1ghm/2027-waste-collection-guide.pdf` | HTTP 200, 2,734,420 bytes |
| Region news | `https://www.niagararegion.ca/news-and-notices/` | HTTP 200; post links parsed from the listing (no RSS present) |

## Tools (toolset `niagara-region`)

- `region_status` — feed reachability/sizes/dates, GTFS cache state, settings and
  per-source live probes (`probe=false` skips the network).
- `transit_routes` — list/search routes from static GTFS (`query`, `limit` 1–200,
  `offset`, `refresh`).
- `transit_stops_near` — `lat`, `lon`, `radius_km` (default 2), `limit`; haversine over
  `stops.txt`, sorted by distance.
- `transit_next` — `stop` (stop_id / stop_code / stop name), optional service `date`
  (default today, America/Toronto), `limit`. Evaluates `calendar.txt` +
  `calendar_dates.txt`, including the previous service day for 24:00+ trips.
- `transit_route_detail` — `route` (id / short / long name) → stops of a representative
  trip (longest active on the selected date) in `stop_sequence` order.
- `transit_realtime` — GTFS-RT vehicle positions decoded with a minimal protobuf wire
  parser (`gtfsrt.py`). Optional `lat`+`lon`+`radius_km` proximity filter and `route`
  filter. If decoding ever fails it returns health + byte counts, never invented
  positions. Trip-updates/alerts are health-only.
- `waste_lookup` — **guide-based**: `municipality` or `address` (municipality detected
  in text) → Week A / Week B garbage cycle from the 2027 guide, full mapping, rules
  (green bin weekly, curb by 7 a.m.), finder deep link, guide PDF and Region Waste App
  package (`ca.niagararegion.recollect.waste`). No per-address day is claimed.
- `opendata_search` — CKAN `package_search` (`query`, `org` → `fq=organization:<org>`,
  `limit` rows, `offset`).
- `region_news` — latest posts parsed from the news-and-notices listing (`limit`).

### Waste weeks (2027 Waste Collection Guide)

- **Week A** garbage: Fort Erie, Niagara-on-the-Lake, Pelham, St. Catharines, Thorold,
  Wainfleet, West Lincoln
- **Week B** garbage: Grimsby, Lincoln, Niagara Falls, Port Colborne, Welland
- Green bin (organics): weekly · Garbage: biweekly · Curb by **7:00 a.m.**

## Static GTFS caching

The zip is downloaded via the allow-listed transport (plain HTTP is permitted only
for `68.71.24.110`; everything else is HTTPS to an allow-listed host), parsed with
stdlib `csv`/`zipfile`, and cached for `cache_ttl_seconds` (default 86400):

- small tables (routes, stops, trips, calendar, calendar_dates, feed/agency info)
  as JSON in profile plugin state under `gtfs_feed_v1`;
- `stop_times.txt` as a file under the plugin data dir (`gtfs/stop_times.txt`).

`refresh=true` on the GTFS tools (CLI `--refresh`) bypasses the cache.

## CLI

`eva niagara-region status|routes|stops|next|route|realtime|waste|opendata|news` —
every subcommand supports `--json`; errors print `✗ …` and exit 1.

```text
eva niagara-region status [--no-probe] [--json]
eva niagara-region routes [QUERY] [--limit N] [--offset N] [--refresh] [--json]
eva niagara-region stops --lat LAT --lon LON [--radius-km KM] [--limit N] [--refresh] [--json]
eva niagara-region next STOP [--limit N] [--date YYYY-MM-DD] [--refresh] [--json]
eva niagara-region route ROUTE [--date YYYY-MM-DD] [--refresh] [--json]
eva niagara-region realtime [--lat LAT --lon LON] [--radius-km KM] [--route R] [--limit N] [--json]
eva niagara-region waste [--address TEXT] [--municipality NAME] [--json]
eva niagara-region opendata [QUERY] [--org SLUG] [--limit N] [--offset N] [--json]
eva niagara-region news [--limit N] [--json]
```

## Settings

| Setting | Default | Range | Purpose |
| --- | --- | --- | --- |
| `cache_ttl_seconds` | 86400 | 0–604800 | Static GTFS cache lifetime in profile state/data dir (0 disables) |
| `request_timeout_seconds` | 30 | 1–120 | Per-request HTTP timeout (incl. the GTFS zip download) |

## Caveats and disclosure

- Static GTFS is a snapshot: schedules change between feed publications and never
  reflect delays. `transit_next` lists scheduled times.
- GTFS-RT positions are as published by the Region; entities without a plausible
  position are skipped and counted. Realtime data can lag or be absent.
- `waste_lookup` is **guide-based** — your exact collection weekday depends on your
  address; confirm in the [finder](https://www.niagararegion.ca/garbage-and-organics/residential-waste-collection/find-your-collection-day/)
  or the Region Waste App.
- CKAN includes historical/unmaintained datasets; check `metadata_modified`.
- Read-only requests to the fixed allow-listed hosts only (`68.71.24.110`,
  `maps.niagararegion.ca`, `gtfs.niagaratransit.ca`, `niagaraopendata.ca`,
  `www.niagararegion.ca`) through Eva's HTTP service or a public-address-guarded
  urllib fallback. No API keys, POSTs, subprocesses, telemetry or background polling.
  Public municipal/Region information only; no personal data.
