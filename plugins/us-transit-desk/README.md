# us-transit-desk

Eva plugin `us-transit-desk` (toolset `us-transit`) — United States public
transit across 21 agencies: static GTFS schedules (routes, stops-near,
next departures, route detail) plus GTFS-Realtime vehicle positions where a
keyless/unlocked feed exists. It generalizes the `canada-transit-desk` GTFS
engine (stdlib `csv`/`zipfile` parsing, `calendar.txt` + `calendar_dates.txt`
service-day evaluation, haversine stops-near, minimal GTFS-RT protobuf wire
decode) with per-agency configs. See `plugin.yaml` for the manifest and
`service.py` for the exact per-agency verification strings.

## Agencies (live-verified 2027-01-02)

Every URL below was probed live on 2027-01-02. "Parsed" = data rows in the
downloaded zip (header excluded); "decoded" = vehicle entities decoded by
the shipped protobuf parser at probe time. Agencies whose realtime feed
does not verify degrade to static-only / health-only results — positions
are never invented.

| Agency | Static GTFS (parsed) | GTFS-Realtime vehicles | Notes |
| --- | --- | --- | --- |
| `mta-nyc` New York | subway zip `gtfs_subway.zip` 5,606,305 B — 29 routes / 1,488 stops / 20,310 trips | keyless bus `gtfsrt.prod.obanyc.com/vehiclePositions` — **2,302 decoded** (TU 4,226 ent., alerts 81) | Configured RT is MTA **bus**. Subway line feeds (nyct/gtfs…) verified HTTP 200 but their VehiclePositions carry **no Position lat/lon** (stop/status/timestamp + NYCT extension) → skipped as no-position, never invented coordinates. Bus static is six borough zips, not combined |
| `septa-bus` | 25,329,633 B — 168 / 14,074 / 43,445 | keyless — **880 decoded** (TU 1,173, alerts 94) | `septa-pa-us` feeds |
| `septa-rail` | 655,925 B — 13 / 156 / 1,321 | keyless — **33 decoded** (TU 33, alerts 8) | `septarail-pa-us` feeds |
| `king-county-metro` Seattle | 10,948,960 B — 142 / 6,271 / 31,695 (4 agency rows) | keyless S3 — **418 decoded** (TU 903, alerts 53) | `kcm-alerts-realtime-prod` |
| `la-metro-bus` | GitLab `weekly-updated-service/gtfs_bus.zip` 22,189,864 B — 113 / 11,900 / 33,069 | **health-only**: Swiftly HTTP 401 Invalid Credentials | Swiftly needs a free Authorization-header key (goswift.ly/realtime-api-key); no Swiftly setting in this plugin → static-only + visible 401 health |
| `la-metro-rail` | GitLab `gtfs_rail.zip` 1,406,754 B — 6 / 463 / 8,166 | **health-only**: Swiftly `lametro-rail` HTTP 401 | Daily-updated rail zip from `master` branch |
| `capmetro` Austin | data.texas.gov `r4v4-vz24` 47,780,145 B — 71 / 2,356 / 35,698 | keyless — **261 decoded** (TU 1,518 ent.) | No `calendar.txt` (calendar_dates-only, handled); Socrata 302 → `*.amazonaws.com` presigned (redirect allow-list, this agency only); no verified alerts dataset |
| `mbta` Boston | 25,129,746 B — 398 / 10,320 / 119,122 (2 agency rows) | keyless CDN `.pb` — **461 decoded** (TU 995, alerts 82) | Documented `/realtime/*.pb` paths (guessed `/realtime/gtfsrt/*` 403). `mbta_api_key` **optional**: appended as `api_key=` when set, redacted; absence never blocks |
| `cta` Chicago | 99,954,395 B — 132 / 11,146 / 96,361 (~100 MB, largest zip; 220 MB cap) | **key-required** (`?key=` param); no-key errCd 100, dummy errCd 101 | Set `cta_api_key` / `CTA_API_KEY`; otherwise labelled `key_missing`. `.json` variants exist; `.pb` configured |
| `wmata-bus` | **keyed zip** — no-key HTTP 401 (GET only, HEAD 404s) | **key-required** header; dummy header → 401 invalid | Set `wmata_api_key` / `WMATA_API_KEY` (`api_key` header to api.wmata.com only). Static tools also return `key_missing` without it. No counts claimed |
| `wmata-rail` | **keyed zip** — no-key HTTP 401 | **key-required** header | Same key handling as bus (separate rail zip/feed) |
| `bart` | `bart.gov/dev/schedules/google_transit.zip` 767,097 B — 14 / 291 / 2,689 | **health-only**: no vehiclepositions feed exists (`.pb` guesses 404); `tripupdate.aspx` 70 TU ent., `alerts.aspx` header-only | TU/alerts probed health-only; no train positions invented |
| `sf-muni` | `muni_gtfs-current.zip` 8,826,905 B — 68 / 3,240 / 34,668 | **key-required** (`api_key=` param via 511); no-key/dummy → HTTP 401 | Set `sf511_api_key` / `SF511_API_KEY`. Static configured from the keyless SFMTA host (511-hosted variant needs the key) |
| `rtd-denver` | 21,378,227 B — 132 / 8,179 / 44,475 | keyless new canonical — **423 decoded** (TU 527, alerts 80) | `open-data.rtd-denver.com/files/gtfs-rt/rtd/` (old path served identical bytes at probe) |
| `dart-dallas` | `dart.org/transitdata/latest/google_transit.zip` 8,208,585 B — 92 / 6,982 / 19,325 | **health-only**: Azure APIM portal subscription only, no public pb URL verified | ⚠️ `ridedart.com` feeds are **Des Moines DART (Iowa)**, not Dallas — deliberately not claimed |
| `marta-atlanta` | 31,705,702 B — 86 / 7,033 / 60,372 | keyless — **148 decoded** (TU 486 ent.; alerts header-only 0 ent.) | `alert/alerts.pb` verified HTTP 200 empty at probe |
| `valley-metro-phoenix` | **status-only**: CKAN zip HTTP 403 `SignatureDoesNotMatch` ×2 (www + non-www) | **health-only**: Mecatran **JSON** feeds with embedded vendor key | No zip parsed, no counts claimed; vendor key in public resource URLs is **not** reused. Tools return `static_unavailable` |
| `via-san-antonio` | 16,202,593 B — 91 / 6,100 / 29,254 | keyless over **plain HTTP** — **404 decoded** (TU 837, alerts 55) | `gtfs.viainfo.net` HTTPS times out; http allow-listed for this host only |
| `mts-san-diego` | 5,033,488 B — 104 / 4,359 / 25,609 (2 agency rows) | **health-only**: OneBusAway `?key=` required (no-key → HTTP 500 Tomcat) | No MTS key setting in this plugin. Mecatran alerts URL embeds a vendor key — not configured/reused |
| `metro-houston` | ResourceSpace zip 12,653,810 B — 120 / 8,804 / 21,878 | **health-only**: APIM subscription (TU/alerts 401; VP guesses 404) | Static-only in practice until METRO portal key exists |
| `trimet-portland` | HTTPS `gtfs.zip` 42,924,826 B — 81 / 6,007 / 64,564 (3 agency rows) | **health-only**: `appID` required (all three feeds HTTP 403 without) | No TriMet appID setting in this plugin; HTTPS hosts configured (http form also 403s) |

Excluded: **NJ Transit** — its GTFS-Realtime needs daily-refresh tokens
(excluded by design) and guessed static zip URLs on www.njtransit.com
returned HTTP 404 at probe time, so no NJ Transit entry is configured
rather than fabricating one. It is recorded in `transit_status` fallbacks.

## Tools (toolset `us-transit`)

All GTFS tools take `agency` (keys above; city aliases like `nyc`, `seattle`,
`boston`, `chicago`, `denver`, `dallas`, `phoenix`, `houston`, `portland`
also resolve).

- `transit_status` — per-agency verification strings, cache state, settings
  (key presence/source/required only, never values), labelled probes.
  `probe=false` = no network. Single-agency probe loads that static feed;
  all-agency probe checks RT health + cache only (no 100 MB downloads).
- `transit_routes` — `agency`, optional `query`, `limit` 1–200, `offset`, `refresh`.
  WMATA without a key → labelled `key_missing`; Valley Metro → `static_unavailable`.
- `transit_stops_near` — `agency`, `lat`, `lon`, `radius_km` (default 2), `limit`; haversine over `stops.txt`.
- `transit_next` — `agency`, `stop` (id/code/name), optional service `date`
  (default today in the **feed's** `agency_timezone`, falling back to the
  agency default: New York/Chicago/Los Angeles/Denver/Phoenix as applicable).
  Evaluates calendar + exceptions, includes the previous service day for
  24:00+ trips. `frequencies.txt` trips are not expanded (flagged).
- `transit_route_detail` — `agency`, `route` → stops of a representative trip
  (longest active on the selected date) in `stop_sequence` order.
- `transit_realtime` — `agency`, optional `lat`+`lon`+`radius_km` and `route`
  filters, `limit` 1–500. Decodes vehicle positions where keyless; otherwise
  returns a labelled `key_missing` / `health_only` / `unavailable` result
  with endpoint health — **never invented positions**. Trip-updates/alerts
  are health-only (bytes + entity counts). MBTA without a key still decodes
  (keyless CDN feeds; `mbta_api_key` optional).

## Static GTFS caching

Per agency: zip downloaded through the allow-listed transport (redirects
followed only to allow-listed hosts — plus `*.amazonaws.com` for CapMetro's
presigned Socrata objects), parsed with stdlib `csv`/`zipfile`, cached for
`cache_ttl_seconds` (default 86400):

- small tables (routes, stops, trips, calendar, calendar_dates, feed/agency
  info) as JSON in profile plugin state under `gtfs_feed_v1:<agency>`;
- `stop_times.txt` as a file under the plugin data dir (`gtfs/<agency>/stop_times.txt`).

Download cap is 220 MB (CTA's verified zip is ~100 MB; WMATA bus is in the
~50 MB class). `refresh=true` (CLI `--refresh`) bypasses the cache. WMATA
zips are fetched with the `api_key` header (GET only — HEAD 404s there).

## CLI

`eva us-transit status|routes|stops|next|route|realtime` — every
subcommand supports `--json`; errors print `✗ …` and exit 1.

```text
eva us-transit status [--agency AGENCY] [--no-probe] [--json]
eva us-transit routes AGENCY [QUERY] [--limit N] [--offset N] [--refresh] [--json]
eva us-transit stops AGENCY --lat LAT --lon LON [--radius-km KM] [--limit N] [--refresh] [--json]
eva us-transit next AGENCY STOP [--limit N] [--date YYYY-MM-DD] [--refresh] [--json]
eva us-transit route AGENCY ROUTE [--date YYYY-MM-DD] [--refresh] [--json]
eva us-transit realtime AGENCY [--lat LAT --lon LON] [--radius-km KM] [--route R] [--limit N] [--json]
```

## Settings

| Setting | Default | Range | Purpose |
| --- | --- | --- | --- |
| `cache_ttl_seconds` | 86400 | 0–604800 | Parsed static GTFS cache lifetime per agency (0 disables) |
| `request_timeout_seconds` | 30 | 1–120 | Per-request HTTP timeout (incl. GTFS zip downloads; CTA's zip is ~100 MB) |
| `cta_api_key` | — | secret | Free CTA beta `key` param (setting first, then `CTA_API_KEY` env); to transitdata.transitchicago.com only; shown as `key=***`; required for CTA realtime |
| `wmata_api_key` | — | secret | WMATA subscription key as `api_key` **header** (setting first, then `WMATA_API_KEY` env); to api.wmata.com only; required for WMATA static + realtime |
| `sf511_api_key` | — | secret | Free 511.org token as `api_key` param (setting first, then `SF511_API_KEY` env); to api.511.org only; shown as `api_key=***`; required for SF Muni realtime |
| `mbta_api_key` | — | secret | **Optional** MBTA key as `api_key` param (setting first, then `MBTA_API_KEY` env); to cdn.mbta.com only; shown as `api_key=***`; keyless `.pb` feeds used when unset |

## Caveats and disclosure

- Static GTFS is a snapshot: schedules change between publications and never
  reflect delays. `transit_next` lists scheduled times.
- MTA NYC combines a subway static feed with bus realtime feeds (the only
  MTA feeds with decodable coordinates). Subway VehiclePositions have no
  standard Position — trains are estimated between stations via the NYCT
  extension — so they are counted as skipped, never plotted with invented
  coordinates.
- Health-only agencies (LA Metro Swiftly 401, BART no-VP, Dallas DART
  portal, Valley Metro JSON/broken-static, MTS key, Houston APIM,
  TriMet appID) return endpoint health instead of positions.
- Read-only GETs to the fixed per-agency allow-listed hosts in `plugin.yaml`
  through Eva's HTTP service or a public-address-guarded urllib fallback.
  Plain HTTP only for VIA's realtime host (`gtfs.viainfo.net`). No POSTs,
  subprocesses, telemetry or background polling. API keys go only to their
  own agencies' APIs and are scrubbed from all output/errors; no third-party
  vendor key embedded in a public URL (Valley Metro / MTS Mecatran) is
  reused. Public transit information only; no personal data.
