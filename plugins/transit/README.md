# Transit

World-wide public-transit feed discovery, stop and departure lookup, keyless TTC
GTFS-Realtime and multi-agency service alerts for Eva — a first-party plugin in the
`AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `transit`): `transit_feeds`, `transit_nearby`, `transit_departures`,
  `transit_ttc`, `transit_alerts`, `transit_realtime`
- **CLI**: `eva transit feeds | nearby | departures | ttc | alerts | realtime`
- **Keyless sources**: Mobility Database catalog (`raw.githubusercontent.com`,
  `files.mobilitydatabase.org`), TTC GTFS-RT textproto (`gtfsrt.ttc.ca`,
  `bustime.ttc.ca`), Transport for London Unified API (`api.tfl.gov.uk`), OpenStreetMap
  Nominatim (place geocoding only)
- **Optional keys** (`optional_env`): `TRANSITLAND_API_KEY`, `GO_API_KEY`,
  `STM_API_KEY`, `TRANSLINK_API_KEY`
- **Requires**: Eva `>=1.1.0`; Python standard library only (no third-party packages)

## Install

From the catalog (once published) or a local checkout:

```bash
eva plugins install transit --enable
```

Keys are optional secrets set through Eva:

```bash
eva secrets set TRANSITLAND_API_KEY      # free key: https://www.transit.land/documentation/rest-api/
eva secrets set GO_API_KEY               # Metrolinx OpenDataAPI: https://api.openmetrolinx.com/OpenDataAPI/Help
eva secrets set STM_API_KEY              # STM API Hub: https://portail.developpeurs.stm.info/apihub/
eva secrets set TRANSLINK_API_KEY        # TransLink Open API: https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources
```

Nothing below needs a key except the Transitland tools and the GO / STM / TransLink
realtime feeds.

## Data sources

| Source | Host | Key | What it provides |
|---|---|---|---|
| Mobility Database catalog — GitHub JSON | `api.github.com` (git tree listing), `raw.githubusercontent.com/MobilityData/mobility-database-catalogs/main/...` | none | One JSON file per GTFS / GTFS-Realtime feed (`catalogs/sources/gtfs/schedule/*.json`, `catalogs/sources/gtfs/realtime/*.json`): provider, name, URLs, authentication, status, static reference. |
| Mobility Database CSV export | `files.mobilitydatabase.org/feeds_v2.csv` | none | Official bulk export of the same metadata (~3 MB). Used when a query matches more catalog files than `catalog_detail_fetch_limit` (or filters on `status`), so broad searches stay one request. |
| Transitland v2 REST | `transit.land/api/v2/rest` | `TRANSITLAND_API_KEY` (header `apikey`) | `/feeds` search, `/stops` nearby (with `route_stops`), `/stops/{key}/departures`, `/feeds/{key}/download_latest_rt/alerts.json`. |
| TTC GTFS-Realtime | `gtfsrt.ttc.ca`, `bustime.ttc.ca` | none | textproto snapshots: vehicles, subway trip updates, surface trip updates, all alerts, surface alerts. |
| GO Transit / Metrolinx | `api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/...` | `GO_API_KEY` (query `key`) | JSON GTFS-RT: `VehiclePosition`, `TripUpdates`, `Alerts`. |
| STM (Montréal) | `api.stm.info/pub/od/gtfs-rt/ic/v2/...` | `STM_API_KEY` (header `apiKey`) | Protobuf GTFS-RT: `vehiclePositions`, `tripUpdates` (no alerts feed). |
| TransLink (Metro Vancouver) | `gtfsapi.translink.ca/v3/...` | `TRANSLINK_API_KEY` (query `apikey`) | Protobuf GTFS-RT: `gtfsposition`, `gtfsrealtime`, `gtfsalerts`. |
| Transport for London (TfL) Unified API | `api.tfl.gov.uk` | none (optional `tfl_app_key` setting, query `app_key`) | Line statuses (`/Line/Mode/{modes}/Status?detail=true`) for tube/dlr/overground/elizabeth-line/tram/bus; NaPTAN stop id or station-name resolution (`/StopPoint/Search/{query}`) and live arrival predictions (`/StopPoint/{id}/Arrivals`). |
| OpenStreetMap Nominatim | `nominatim.openstreetmap.org/search` | none | Forward geocoding for `transit_nearby(place=...)` only. |

### Mobility Database catalog details

The catalog repo has no aggregate JSON file. `transit_feeds` works in two steps:

1. **Listing** — `GET https://api.github.com/repos/MobilityData/mobility-database-catalogs/git/trees/main?recursive=1`
   (one request, cached `catalog_cache_ttl_seconds`, default 24 h) gives every path. The
   filename carries the country code, provider slug, data type, realtime entity types
   and numeric `mdb_source_id` (for example
   `ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json` → country `CA`,
   type `gtfs_rt`, entity `vp`, id `2140`). Malformed catalog names (trailing `-`,
   doubled `.json`) are still indexed when an id can be read.
2. **Details** — for narrow queries, the matching per-feed JSON files are downloaded from
   `raw.githubusercontent.com` and normalised. Realtime JSON files usually omit `name`
   and `location`: the name falls back to the provider and subdivision/municipality/bbox
   are inherited from the referenced static schedule JSON (`static_reference`) when that
   file is present in the catalog.

When more entries match than `catalog_detail_fetch_limit` (default 30), or `status` is
not `any`, the plugin downloads `feeds_v2.csv` once (3 MB, cached) and filters it
in memory. The CSV export also lists sources that are not in the GitHub catalog files
(about 6 900 GTFS rows vs 3 800 catalog files at the time of writing), so broad CSV
results can outnumber the catalog-file candidates; `catalog.notice` says when the CSV
path was used. Every record carries `source` (`github_catalog_json` or
`mobility_database_csv`).

Country/subdivision/municipality come from the catalog metadata, not from live service
checks. Authentication labels: `0` = none, `1` = API key as query parameter, `2` = API
key as HTTP header, `3` = ad-hoc (see `authentication_info`).

### Protected keys and disclosure

- **Transitland** — the key is sent only in the `apikey` request header, never in a URL;
  endpoints returned to callers contain no key.
- **GO / TransLink / TfL** — the key is a query parameter (`key=` / `apikey=` /
  `app_key=`) because those APIs require it; the `feed.endpoint` (and TfL `feed.endpoint`)
  returned by the tools is the bare URL without the query string, and transport errors
  never echo the URL or the key. `tfl_app_key` is a plugin setting (not an env secret),
  and `TransitService._redact` masks it from upstream error text.
- **STM** — the key is sent in the `apiKey` request header.
- All keys are read through Eva secrets (`optional_env`), or for TfL the optional
  `tfl_app_key` setting, are never logged or echoed, and are redacted from error text
  through `services.redaction` when available.
- No key is ever stored on disk by the plugin.

## Tools

All tool results include the provider attribution. Error responses are `ToolError`
objects with `details.reason` (see **Error reasons**).

### `transit_feeds`

Discover GTFS schedule and GTFS-Realtime feeds worldwide from the Mobility Database
catalog (keyless); optionally search Transitland's `/feeds`.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string \| null | `null` | Free text matched against provider/location words in the catalog filename slug; acronyms match initials of contiguous words (`TTC` → `toronto transit commission`). |
| `country` | string \| null | `null` | Two-letter ISO 3166-1 alpha-2 code (`CA`, `US`, `FR`...). |
| `data_type` | `all` \| `gtfs` \| `gtfs_rt` | `all` | Schedule feeds, realtime feeds, or both. |
| `entity_type` | `vp` \| `tu` \| `sa` \| null | `null` | Realtime entity filter: vehicle positions, trip updates, service alerts. Realtime feeds only. |
| `mdb_id` | int ≥ 1 \| null | `null` | Exact Mobility Database numeric id. |
| `status` | `any` \| `active` \| `deprecated` \| `inactive` \| `development` \| `future` | `any` | Feed status filter. |
| `source` | `mobility_database` \| `transitland` | `mobility_database` | `transitland` searches the live Transitland `/feeds` endpoint instead (supports only `query`, `data_type`, `limit`; requires the key). |
| `limit` | int 1–100 | `20` | Maximum feeds returned. |
| `offset` | int ≥ 0 | `0` | Matching feeds to skip. |
| `refresh` | bool | `false` | Bypass cached catalog index/JSON/CSV. |

Returns:

```
{attribution, catalog, total, count, offset, limit, feeds}
```

`catalog` is `{source, fetched_at, cache_age_seconds, cached, stale, cache_error, notice,
index_entries, candidates, truncated}`. Each Mobility Database feed is:

```json
{
  "mdb_source_id": 2140,
  "id": "mdb-2140",
  "name": "Toronto Transit Commission (TTC)",
  "provider": "Toronto Transit Commission (TTC)",
  "country_code": "CA",
  "subdivision": "Ontario",
  "municipality": "Toronto",
  "data_type": "gtfs_rt",
  "entity_types": ["vp"],
  "status": "development",
  "is_official": true,
  "direct_download": "https://bustime.ttc.ca/gtfsrt/vehicles",
  "latest_url": null,
  "authentication_type": 0,
  "authentication": "none",
  "api_key_parameter_name": null,
  "authentication_info": null,
  "license_url": "https://open.toronto.ca/dataset/ttc-bustime-real-time-next-vehicle-arrival-nvas/",
  "static_reference": ["2253"],
  "features": [],
  "note": null,
  "bbox": {"min_latitude": 43.591811, "max_latitude": 43.909707, "min_longitude": -79.649908, "max_longitude": -79.123111},
  "catalog_path": "catalogs/sources/gtfs/realtime/ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json",
  "catalog_url": "https://raw.githubusercontent.com/MobilityData/mobility-database-catalogs/main/catalogs/sources/gtfs/realtime/ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json",
  "source": "github_catalog_json"
}
```

CSV-backed records carry `source: "mobility_database_csv"`, `catalog_path: null`,
`catalog_url: null`, and `mdb_source_id` only when the CSV `id` has the `mdb-<n>` form
(newer CSV ids are slugs such as `jbda-...-vp`).

With `source: "transitland"` each feed is `{source, onestop_id, id, name, spec, urls,
license, authorization, active_feed_version, languages}`.

Honest limits: the unauthenticated GitHub API allows 60 requests/hour (the tree listing is
one request, cached); raw per-feed downloads are capped per call; `status`, `name` and
location are catalog metadata that may lag the provider; catalog metadata is CC0 but each
feed keeps its own licence and may require credentials (`authentication`,
`api_key_parameter_name`, `authentication_info`).

### `transit_nearby`

Stops within a radius of a place or coordinate (Transitland).

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `place` | string \| null | `null` | Place name geocoded with OpenStreetMap Nominatim. Provide `place` OR both `lat` and `lon`. |
| `lat` / `lon` | float | `null` | WGS84 decimal degrees. |
| `radius_m` | int 100–10000 | `800` | Search radius; Transitland's maximum is 10 km. |
| `limit` | int 1–50 | `10` | Maximum stops returned, nearest first. |
| `routes` | bool | `true` | Include the routes serving each stop (`route_stops`). |
| `alerts` | bool | `false` | Attach current alerts to each stop. |
| `refresh` | bool | `false` | Bypass the cached geocode. |

Returns `{attribution, geocode_attribution, place, resolved_place, latitude, longitude,
radius_m, total, count, limit, stops}`. Each stop is `{stop_id, onestop_id, name, code,
description, location_type, platform_code, wheelchair_boarding, timezone, latitude,
longitude, place, feed_onestop_id, distance_m, routes, alerts}`; `distance_m` is
straight-line haversine. Each route is `{route_id, onestop_id, short_name, long_name,
type, type_basic, color, description, agency_id, agency_name}`.

Honest limits: Transitland only indexes operators it has imported; `total` equals the
number of stops returned (the API limit applies, no server-side total); distances are
straight-line, not walking distances; routes come from Transitland's `include_routes`
selection (`route_stops`) and are empty if a record has none or the field is absent.

### `transit_departures`

Scheduled and realtime-estimated departures for one stop (Transitland, default) or live
TfL arrival predictions (`source="tfl"`, keyless).

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `stop` | string | required | Transitland stop key (Onestop ID `s-9q9p1bc1td-lakemerritt`, integer id, or `<feed_onestop_id>:<gtfs_stop_id>`) — or with `source="tfl"` a TfL NaPTAN/StopPoint id (`940GZZLUKSX`, `HUBKGX`) or a station/stop name to resolve through TfL search (`Kings Cross`). |
| `source` | `transitland` \| `tfl` | `transitland` | Provider: Transitland (needs `TRANSITLAND_API_KEY`) or TfL (keyless; optional `tfl_app_key` setting). |
| `limit` | int 1–50 | `10` | Maximum departures. |
| `next_seconds` | int 60–86400 | `3600` | Look-ahead window (Transitland `next`; TfL filters predictions by `timeToStation`). |
| `route` | string \| null | `null` | Client-side filter on `route_id` or route short name (line id/name for TfL); comma-separated values OR-ed. |
| `relative_date` | label \| null | `null` | `TODAY`, `TOMORROW`, `NEXT_FRIDAY`, ... (Transitland only; TfL rejects it with invalid-argument). |
| `alerts` | bool | `true` | Transitland: include alerts on the stop and each departure's route/trip. TfL ignores it (`stop_alerts: []`); use `transit_alerts(source="tfl")`. |

Returns `{attribution, stop, stop_alerts, window_seconds, relative_date, route, total,
count, limit, departures}` (TfL adds `source`, `feed`, `truncated`, `notes`). Each
departure is `{trip_id, trip_headsign, trip_short_name, direction_id, route_id,
route_short_name, route_long_name, route_type, route_color, agency_id, agency_name,
stop_sequence, stop_headsign, scheduled, scheduled_utc, scheduled_local, estimated,
estimated_utc, estimated_local, estimated_delay_seconds, delay_seconds,
uncertainty_seconds, arrival_scheduled_utc, arrival_estimated_utc, schedule_relationship,
pickup_type, drop_off_type, service_date, date, alert_count, alerts}`, sorted by
estimated (else scheduled) UTC time.

Honest limits: `estimated_*` fields are null when no GTFS-RT TripUpdate matched;
Transitland does not estimate arrivals from vehicle positions alone; stops with
`frequencies.txt` schedules or outside the feed's active service dates may return no
departures; for Transitland `total` reflects the filtered set returned (its `limit`
applies server-side). For `source="tfl"`: arrivals are live predictions only — there is
no scheduled baseline, so `scheduled_*`, delay and `schedule_relationship` are null and
`estimated` / `estimated_utc` come from TfL `expectedArrival`; TfL adds `vehicle_id`,
`mode_name`, `time_to_station_seconds`, `platform_name`, `current_location`, `direction`,
`destination_name`, `station_name` and `naptan_id` to each departure and `modes` /
`resolved_from` to `stop`. Station-name resolution calls `/StopPoint/Search/{query}` with
`includeHubs=false` (hub ids such as `HUBKGX` return empty arrivals) and prefers a rail
match; ids matching NaPTAN/StopPoint patterns (`940GZZLUKSX`, `490000129D`, `HUBKGX`) go
straight to `/StopPoint/{id}/Arrivals`. `total` is the number of matching predictions
before `limit`; `count` is the page size and `truncated` says whether more matched.

### `transit_ttc`

Keyless Toronto Transit Commission GTFS-Realtime textproto.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `kind` | `vehicles` \| `subway_trips` \| `bus_trips` \| `alerts` \| `bus_alerts` | `vehicles` | Feed to read (see endpoints below). |
| `route` | string \| null | `null` | Route id filter; comma-separated values OR-ed. |
| `vehicle` | string \| null | `null` | Vehicle id/label filter (vehicles, trips). |
| `stop` | string \| null | `null` | GTFS stop_id filter (current stop, any stop_time_update, or alert informed entity). |
| `lat` / `lon` | float | `null` | Vehicle proximity filter (both required). |
| `radius_km` | float 0.1–50 | `1.0` | Proximity radius; adds `distance_km`, sorts nearest first. |
| `query` | string \| null | `null` | Free-text filter for alert kinds. |
| `active_only` | bool | `true` | Alert kinds: keep only alerts whose active period covers now. |
| `limit` | int 1–500 | `50` | Maximum items. |
| `offset` | int ≥ 0 | `0` | Matching items to skip. |

Feeds:

| `kind` | Endpoint |
|---|---|
| `vehicles` | `https://gtfsrt.ttc.ca/vehicles/position?format=text` |
| `subway_trips` | `https://gtfsrt.ttc.ca/trips/subway?format=text` |
| `bus_trips` | `https://bustime.ttc.ca/gtfsrt/trips?debug=true` (several MB) |
| `alerts` | `https://gtfsrt.ttc.ca/alerts/all?format=text` |
| `bus_alerts` | `https://bustime.ttc.ca/gtfsrt/alerts?debug=true` |

`bustime.ttc.ca/gtfsrt/vehicles?debug=true` was byte-identical to the `gtfsrt.ttc.ca`
vehicles document when checked, so it is not a separate kind.

Returns `{attribution, source: "ttc", kind, feed: {endpoint, fetched_at, header}, total,
count, offset, limit, <vehicles|trip_updates|alerts>}` plus `active_only` for alert kinds.

- Vehicles: `{entity_id, vehicle_id, label, route_id, trip_id, direction_id, start_date,
  start_time, schedule_relationship, latitude, longitude, bearing, speed, odometer,
  current_stop_sequence, current_status, stop_id, occupancy_status, congestion_level,
  timestamp, timestamp_epoch, age_seconds}` (+ `distance_km` when proximity-filtered).
- Trip updates: `{entity_id, trip_id, route_id, direction_id, start_date, start_time,
  schedule_relationship, vehicle_id, vehicle_label, timestamp, timestamp_epoch, delay,
  stop_time_updates: [{stop_sequence, stop_id, arrival_time, arrival_delay,
  arrival_uncertainty, departure_time, departure_delay, departure_uncertainty,
  schedule_relationship}]}`.
- Alerts: `{entity_id, header_text, description_text, tts_header_text,
  tts_description_text, cause, effect, severity_level, url, active_periods: [{start,
  end, start_epoch, end_epoch}], informed_entities: [{agency_id, route_id, route_type,
  direction_id, stop_id, trip_id}], active}`.

Honest limits: TTC's `alerts/all` textproto mixes classic textproto entities with a few
JSON-style `entity { ... }` blocks (quoted camelCase keys, arrays); the parser accepts
both. Vehicle counts and alert counts fluctuate (about 1 230 vehicles and 23 active
alerts at the time of writing); `subway_trips` covers only subway routes (route ids
`1`, `2`, `4`, `6`), surface trip updates are the large `bus_trips` feed; TTC GTFS-RT
carries no trip updates for surface routes in the subway file and omits `label` on its
vehicles. Times are UTC ISO 8601. Data is informational only.

### `transit_alerts`

Service alerts from TTC, Transitland, GO, TransLink or TfL in one shape.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `source` | `ttc` \| `transitland` \| `go` \| `translink` \| `tfl` | `ttc` | Alert provider. |
| `feed` | string \| null | `null` | Transitland feed key (Onestop ID e.g. `f-trimet~rt` or integer id); required when `source` is `transitland`. |
| `mode` | string \| null | `null` | TfL only: comma-separated modes from `tube`, `dlr`, `overground`, `elizabeth-line`, `tram`, `bus` (default `tube,dlr,overground,elizabeth-line,tram`; add `bus` explicitly). |
| `route` | string \| null | `null` | Informed-entity route id filter (TfL line id, e.g. `victoria`); comma-separated values OR-ed. |
| `stop` | string \| null | `null` | Informed-entity stop id filter; comma-separated values OR-ed. TfL alerts are line-level and carry no stop entities. |
| `query` | string \| null | `null` | Free-text filter over header/description text, cause/effect and entity ids. |
| `active_only` | bool | `true` | Keep only alerts active at the current time; `false` includes expired/future alerts. |
| `limit` | int 1–200 | `25` | Maximum alerts. |
| `offset` | int ≥ 0 | `0` | Matching alerts to skip. |

Returns `{attribution, source, feed, active_only, total, count, offset, limit, alerts}`
(TfL adds `mode` and `line_statuses`). `feed` is `{endpoint, fetched_at, header}`
(`{onestop_id, endpoint, fetched_at, header}` for Transitland). Alerts use the same shape
as in `transit_ttc`.

Honest limits: feeds without active periods are treated as active; expired notices stay
in the feed and are only hidden when `active_only` is true; translation choice prefers
English, then untagged text, then the first translation. STM has no GTFS-RT alerts feed
here — use `transit_realtime` for its vehicles/trip updates.

TfL alerts come from `GET /Line/Mode/{modes}/Status?detail=true`. Each TfL line status
with severity ≠ 10 (or with a reason) becomes one alert: `header_text` is
`<Line> (<mode>): <status>`, `description_text` is the status/disruption reason,
`cause` maps `PlannedWork` → `MAINTENANCE` and `RealTime` → `OTHER_CAUSE`, `effect` maps
closures/suspensions → `NO_SERVICE`, delays → `SIGNIFICANT_DELAYS`, reduced service →
`REDUCED_SERVICE`, special service → `MODIFIED_SERVICE`, and `severity_level` is
`SEVERE` (severity 1–6), `WARNING` (7 or 9) or `INFO` (0, 8 or 10) — approximate GTFS
mappings. `Good Service` (severity 10, no reason) is normal and omitted from `alerts`;
`line_statuses` summarises every queried line (`line_id`, `name`, `mode`,
`status_severity`, `status`, `statuses`, `reason`, `active`). `validityPeriods` become
`active_periods`; statuses with no validity periods are treated as active. In live
verification (2027-01-02) `/Line/{id}/Disruptions` returned HTTP 404, so disruption text
is read from the inline `lineStatuses[].disruption` objects. `feed.endpoint` omits
`app_key`.

### `transit_realtime`

Keyed realtime feeds for GO Transit / Metrolinx, STM and TransLink.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `agency` | `go` \| `stm` \| `translink` | required | Agency feed. |
| `kind` | `vehicles` \| `trip_updates` \| `alerts` | `vehicles` | Message type. `stm` + `alerts` returns `unsupported_source`. |
| `route` | string \| null | `null` | Route id filter; comma-separated values OR-ed. |
| `vehicle` | string \| null | `null` | Vehicle id/label filter (vehicles, trip updates). |
| `stop` | string \| null | `null` | Stop id filter (current stop, stop_time_update, informed entity). |
| `query` | string \| null | `null` | Free-text filter for alerts only. |
| `active_only` | bool | `true` | Alerts: keep only alerts active now. |
| `limit` | int 1–500 | `50` | Maximum items. |
| `offset` | int ≥ 0 | `0` | Matching items to skip. |

Endpoints:

| Agency | `vehicles` | `trip_updates` | `alerts` | Format | Auth |
|---|---|---|---|---|---|
| `go` | `.../api/V1/Gtfs/Feed/VehiclePosition` | `.../TripUpdates` | `.../Alerts` | JSON (snake_case) | `GO_API_KEY` query `key` |
| `stm` | `.../ic/v2/vehiclePositions` | `.../tripUpdates` | — | protobuf | `STM_API_KEY` header `apiKey` |
| `translink` | `.../v3/gtfsposition` | `.../v3/gtfsrealtime` | `.../v3/gtfsalerts` | protobuf | `TRANSLINK_API_KEY` query `apikey` |

Returns `{attribution, source, agency, kind, feed: {endpoint, fetched_at, header}, total,
count, offset, limit, <vehicles|trip_updates|alerts>}` (+ `active_only` for alerts).
`feed.endpoint` never includes the key.

Honest limits: protobuf decoding covers the documented GTFS-Realtime `FeedMessage` field
numbers and skips unknown extension fields; the GO/STM/TransLink feeds were exercised
offline against fixtures (synthetic protobuf encoded from the GTFS-RT field numbers and a
real keyless MBTA protobuf capture) because no live key was available while building the
plugin. STM publishes no GTFS-RT alerts feed; GO JSON repeated fields are accepted as
either a single object or an array.

## Identifying and matching

- **Feed lookup (catalog)**: query words must all match words or initials in the catalog
  filename slug; ranking favours exact token matches over substrings and acronyms; page
  with `limit`/`offset`.
- **Stop lookup (Transitland)**: pass a stop's `onestop_id` from `transit_nearby` to
  `transit_departures`; `transit_nearby` geocodes `place` through Nominatim and caches
  the result. For TfL, pass a NaPTAN/StopPoint id (`940GZZLUKSX`, `HUBKGX`) or a station
  name; names resolve through `/StopPoint/Search/{query}` with `includeHubs=false` so a
  real stop id (not an empty hub) comes back.
- **Alert filters**: `route`/`stop` match any informed entity; `query` requires every
  whitespace-separated token to appear somewhere in the alert text or entity ids. TfL
  alerts carry one informed entity with `route_id` = TfL line id and no stop id.

## Error reasons (`ToolError.details.reason`)

`invalid_arguments`, `missing_api_key`, `not_found`, `unsupported_source`,
`place_not_found`, `geocode_failed`, `rate_limit`, `refused`, `bad_upstream_response`,
`too_large`, `network`, `upstream`. `details.status` carries the upstream HTTP status
when one was received. Error messages never include API keys, request URLs with keys, or
raw upstream bodies.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `tfl_app_key` | `""` | Optional Transport for London Unified API `app_key` query parameter. Keyless TfL access works without it; an invalid key receives HTTP 429 from TfL (surfaced as `rate_limit`). Sent only to `api.tfl.gov.uk`, omitted from returned endpoints and redacted from error text. |
| `catalog_cache_ttl_seconds` | `86400` | Seconds the Mobility Database tree index, raw per-feed JSON and CSV export stay cached (0–604800; `0` disables caching). |
| `geocode_cache_ttl_seconds` | `2592000` | Seconds a Nominatim place lookup stays cached in profile state (0–31536000; `0` disables). Default 30 days. |
| `catalog_detail_fetch_limit` | `30` | Maximum matching catalog entries fetched individually from `raw.githubusercontent.com` per `transit_feeds` call before switching to the single-request CSV export (1–100). |
| `request_timeout_seconds` | `15` | Per-request HTTP timeout in seconds (1–120). |

```bash
eva config set --force plugins.entries.transit.settings.catalog_detail_fetch_limit 50
```

API keys are `optional_env` secrets, not settings (see above). `tfl_app_key` is an
optional plugin setting, not an env secret.

## Data sources and disclosure

- **Network**: HTTPS only, hosts allowlisted per call (`api.github.com`,
  `raw.githubusercontent.com`, `files.mobilitydatabase.org`, `transit.land`,
  `gtfsrt.ttc.ca`, `bustime.ttc.ca`, `api.tfl.gov.uk`, `nominatim.openstreetmap.org`,
  `api.stm.info`, `gtfsapi.translink.ca`, `api.openmetrolinx.com`), standard port, no
  redirects followed. Requests go through Eva's `services.http` (profile network policy)
  and fall back to a stdlib `urllib` opener with a public-address guard only when no SDK
  HTTP service is present.
- **State**: the catalog tree index, raw per-feed catalog JSON cache and geocodes live in
  profile plugin state; `catalog_cache_ttl_seconds` and `geocode_cache_ttl_seconds`
  govern freshness. A failed catalog/CSV refresh serves the last cached data labelled
  `stale` with `cache_error`; a failed geocode refresh returns the upstream error.
- **Files**: the only writes are the cached Mobility Database CSV under
  `<services.data_dir>/catalog/feeds_v2.csv` (written atomically via a `.csv.tmp`
  sibling). Nothing is written elsewhere.
- **No subprocesses, no telemetry, no background jobs, no self-updating.**
- **Attribution**: Mobility Database catalog metadata is CC0 1.0, each feed keeps its
  own licence (`license_url`); Transitland, TTC, GO/Metrolinx, STM, TransLink and TfL
  data are attributed to their agencies in every result.
- **Limits**: all sources are third-party public data that may lag, omit updates or be
  unavailable; results are informational and not for safety-critical, operational, legal
  or navigation use.

## Tests

The suite is fully offline: fixtures in `tests/fixtures/` (real catalog/TTC captures
plus synthetic Transitland, GO, protobuf and TfL captures) and an in-memory `FakeHttp` —
no network, no subprocesses.

```bash
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" \
  python -m pytest /srv/eva-market/plugins/transit/tests -q
```

Coverage: catalog path/tree parsing and search, GitHub JSON and CSV service flows
(caching, stale fallback, truncation, CSV failure), catalog normalisation; Transitland
feed/stop/departure/alert normalisation, geocoding/caching and error paths; TTC
textproto (classic + JSON-hybrid) parsing, vehicle/trip/alert filters, proximity and
paging; protobuf decoding (synthetic STM/TransLink and a real MBTA capture), GO JSON
normalisation, keyed agency realtime and unified alerts; TfL line-status alert
normalisation, stop-id/name resolution, arrival predictions, app_key redaction and error
paths; transport retries, caps, guards and key non-leakage; every tool through
`TestHost` and every CLI command.

## Platform notes

Pure Python standard library, no OS-specific code. Works on Linux, macOS, Windows,
FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object, tool declarations, CLI commands |
| `tools.py` | `ToolParams` models and tool handlers |
| `service.py` | `TransitService`: catalog discovery, Transitland, TTC, agency feeds, alerts, geocoding |
| `catalog.py` | Mobility Database catalog tree/JSON/CSV parsing, normalisation and search |
| `transitland.py` | Transitland v2 REST client and normalisers |
| `ttc.py` | TTC textproto endpoint table and fetch |
| `tfl.py` | TfL Unified API line statuses, stop search and arrivals, normalisers |
| `textproto.py` | Tolerant textproto / JSON-hybrid parser |
| `gtfsrt.py` | GTFS-RT normalisation (JSON shapes) and the minimal protobuf decoder |
| `transport.py` | `services.http` first, guarded `urllib` fallback |
| `cli.py` | `eva transit …` formatting |
