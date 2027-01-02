# canada-transit-desk

Eva plugin `canada-transit-desk` (toolset `canada-transit`) — Canadian public
transit across 17 agencies: static GTFS schedules (routes, stops-near,
next departures, route detail) plus GTFS-Realtime vehicle positions where a
keyless/unlocked feed exists. It generalizes the `niagara-region-desk` GTFS
engine (stdlib `csv`/`zipfile` parsing, `calendar.txt` + `calendar_dates.txt`
service-day evaluation, haversine stops-near, minimal GTFS-RT protobuf wire
decode) with per-agency configs. See `plugin.yaml` for the manifest and
`service.py` for the exact per-agency verification strings.

## Agencies (live-verified 2027-01-02)

Every URL below was probed live on 2027-01-02. "Parsed" = data rows in the
downloaded zip (header excluded); "decoded" = vehicle entities decoded by
the shipped protobuf parser at probe time.

| Agency | Static GTFS (parsed) | GTFS-Realtime vehicles | Notes |
| --- | --- | --- | --- |
| `ttc` Toronto | CKAN `opendata_ttc_schedules.zip` 28,866,841 B — 230 routes / 9,354 stops / 102,184 trips | keyless `bustime.ttc.ca/gtfsrt/vehicles` — **1,392 decoded** (trips 1,797 ent., alerts 17) | Bus/streetcar only in RT; no subway RT |
| `stm` Montreal | public zip 74,181,968 B — 207 / 8,843 / 254,608 | **key-required** (`apiKey` header); no-key probe → HTTP 400 "Invalid API Key" | Set `stm_api_key` / `STM_API_KEY`; otherwise labelled `key_missing` |
| `miway` Mississauga | 12,713,142 B — 67 / 4,067 / 47,302 | keyless — **182 decoded** (TU 211 ent.) | No alerts endpoint verified (guesses 404) |
| `brampton` | ArcGIS GeoHub item 12,679,189 B — 71 / 2,882 / 50,750 | keyless merged pb — **166 decoded** (TU 146, alerts 0) | Feed tz America/New_York honoured |
| `translink` Vancouver | 39,967,802 B — 238 / 8,952 / 126,446 | **key-required** (`apikey` param); no-key/bad-key → HTTP 403 | Set `translink_api_key` / `TRANSLINK_API_KEY` |
| `calgary` | Open Calgary `npk7-z3bj` 21,592,837 B — 522 / 6,311 / 76,368 | download endpoint header-only (15 B, 0 ent.) at probe ×2; TU 1,133 ent. | 302 → presigned S3 (`*.amazonaws.com` redirect allow-list, this agency only) |
| `ets` Edmonton | 19,126,885 B — 240 / 6,848 / 96,062 (7 agency rows) | keyless HTTPS — **299 decoded** (TU 879, alerts 8) | Regional multi-agency zip |
| `rtc` Québec City | 18,008,374 B — 150 / 8,380 / 36,975 | none published | calendar_dates-only services; RT health-only |
| `bctransit-victoria` (op 48) | 11,682,661 B — 69 / 2,369 / 23,820 | header-only (15 B, 0 ent.) ×3 probes; TU 393, alerts 41 | Via BC Transit open-data tmix links |
| `bctransit-kamloops` (op 46) | 1,358,167 B — 26 / 595 / 4,188 | header-only (15 B, 0 ent.); TU 88, alerts 11 | Via BC Transit open-data tmix links |
| `london` | 4,773,045 B — 38 / 1,946 / 14,500 | **100 decoded over plain HTTP** (TU 514, alerts 30) | `gtfs.ltconline.ca` HTTPS resets; http allow-listed for this host only |
| `regina` | 2,692,974 B — 44 / 1,372 / 6,392 | alerts-only verified (6 ent., health-only) | VP/TU guesses on transitlive.com 404'd |
| `barrie` | **licence-gated** (City acceptance form + CAPTCHA) | probed RT pb decoded 29 — **not auto-fetched** | Direct zip probed: 14 / 562 / 2,643. Plugin returns `licence_gated`, never bypasses the gate |
| `sarnia` | 702,024 B — 18 / 397 / 528 | **88 decoded** at `vehicleupdates.pb` | Transitland's listed VP URL (`tripupdates.pb`) is really trip updates (270 ent., 0 vehicles) |
| `milton` | 442,076 B — 20 / 422 / 1,903 | health-only (TU/alerts listed) | `gtfs-realtime-milton/vehicleupdates.pb` serves **Sarnia** positions (42.97/−82.36) — not claimed as Milton |
| `yellowknife` | Passio vendor feed 77,109 B — 2 / 92 / 155 | none found | Old cityexplorer URL timed out; feed tz America/Edmonton |
| `whitehorse` | 355,486 B — 11 / 192 / 380 | TransLoc JSON only (not protobuf) | Has `frequencies.txt` (flagged); feed tz America/Los_Angeles |

Fallback (documented, unused): Statistics Canada's Canadian Public Transit
Network Database zip returned a Cloudflare **403 challenge** on 2027-01-02
and wasn't needed — every agency above has a direct feed or
licence/status-only handling.

## Tools (toolset `canada-transit`)

All GTFS tools take `agency` (keys above; a few city aliases like `toronto`,
`victoria`, `kamloops` also resolve).

- `transit_status` — per-agency verification strings, cache state, settings
  (key presence/source only, never values), labelled probes. `probe=false`
  = no network. Single-agency probe loads that static feed; all-agency
  probe checks RT health + cache only (no 74 MB downloads by surprise).
- `transit_routes` — `agency`, optional `query`, `limit` 1–200, `offset`, `refresh`.
- `transit_stops_near` — `agency`, `lat`, `lon`, `radius_km` (default 2), `limit`; haversine over `stops.txt`.
- `transit_next` — `agency`, `stop` (id/code/name), optional service `date`
  (default today in the **feed's** `agency_timezone`, falling back to the
  agency default: Toronto/Montreal/Vancouver/Edmonton/Regina/Whitehorse/
  Yellowknife as applicable). Evaluates calendar + exceptions, includes the
  previous service day for 24:00+ trips. `frequencies.txt` trips are not
  expanded (flagged in the feed summary/note).
- `transit_route_detail` — `agency`, `route` → stops of a representative trip
  (longest active on the selected date) in `stop_sequence` order.
- `transit_realtime` — `agency`, optional `lat`+`lon`+`radius_km` and `route`
  filters, `limit` 1–500. Decodes vehicle positions where keyless; otherwise
  returns a labelled `key_missing` / `health_only` / `licence_gated` /
  `unavailable` result with endpoint health — **never invented positions**.
  Trip-updates/alerts are health-only (bytes + entity counts).

## Static GTFS caching

Per agency: zip downloaded through the allow-listed transport (redirects
followed only to allow-listed hosts — plus `*.amazonaws.com` for Calgary's
presigned Socrata objects), parsed with stdlib `csv`/`zipfile`, cached for
`cache_ttl_seconds` (default 86400):

- small tables (routes, stops, trips, calendar, calendar_dates, feed/agency
  info) as JSON in profile plugin state under `gtfs_feed_v1:<agency>`;
- `stop_times.txt` as a file under the plugin data dir (`gtfs/<agency>/stop_times.txt`).

`refresh=true` (CLI `--refresh`) bypasses the cache.

## CLI

`eva canada-transit status|routes|stops|next|route|realtime` — every
subcommand supports `--json`; errors print `✗ …` and exit 1.

```text
eva canada-transit status [--agency AGENCY] [--no-probe] [--json]
eva canada-transit routes AGENCY [QUERY] [--limit N] [--offset N] [--refresh] [--json]
eva canada-transit stops AGENCY --lat LAT --lon LON [--radius-km KM] [--limit N] [--refresh] [--json]
eva canada-transit next AGENCY STOP [--limit N] [--date YYYY-MM-DD] [--refresh] [--json]
eva canada-transit route AGENCY ROUTE [--date YYYY-MM-DD] [--refresh] [--json]
eva canada-transit realtime AGENCY [--lat LAT --lon LON] [--radius-km KM] [--route R] [--limit N] [--json]
```

## Settings

| Setting | Default | Range | Purpose |
| --- | --- | --- | --- |
| `cache_ttl_seconds` | 86400 | 0–604800 | Parsed static GTFS cache lifetime per agency (0 disables) |
| `request_timeout_seconds` | 30 | 1–120 | Per-request HTTP timeout (incl. GTFS zip downloads; STM's zip is 74 MB) |
| `stm_api_key` | — | secret | Free STM RT v2 `apiKey` (setting first, then `STM_API_KEY` env); sent only as a header to `api.stm.info`; never echoed |
| `translink_api_key` | — | secret | Free TransLink RT v3 `apikey` (setting first, then `TRANSLINK_API_KEY` env); sent only as a query param; shown as `apikey=***` |

## Caveats and disclosure

- Static GTFS is a snapshot: schedules change between publications and never
  reflect delays. `transit_next` lists scheduled times.
- Realtime empty feeds happen (Calgary/BC Transit vehicle feeds were
  header-only at probe time): the tool then reports 0 decoded vehicles with
  trip-updates/alerts health alongside, rather than fabricating positions.
- Barrie is deliberately **licence-gated**: the probed direct URLs are
  recorded in `transit_status` for transparency, but this plugin does not
  fetch around the City's licence-acceptance form.
- Milton's tmix realtime path serves Sarnia's vehicles; this plugin says so
  and claims no Milton positions from it.
- Read-only GETs to the fixed per-agency allow-listed hosts in `plugin.yaml`
  through Eva's HTTP service or a public-address-guarded urllib fallback.
  Plain HTTP only for London's realtime host. No POSTs, subprocesses,
  telemetry or background polling. API keys go only to their own agencies'
  APIs and are scrubbed from all output/errors. Public transit information
  only; no personal data.
