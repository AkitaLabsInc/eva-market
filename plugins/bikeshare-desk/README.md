# bikeshare-desk

Eva plugin `bikeshare-desk` — bike-share station availability from public, keyless
feeds: GBFS `station_information` + `station_status` for five cities and London
Santander Cycles through the TfL BikePoint API. Four tools on the `bikeshare-desk`
toolset and `eva bikeshare status|cities|stations|station`.

- **Version:** 0.1.0 · **Author:** Akita Labs · **Licence:** MIT
- **Network:** HTTPS GET only to the fixed GBFS/TfL endpoints below (stdlib `urllib`)
- **Keys:** none — all sources are keyless public feeds
- **Local files / cache / telemetry / subprocesses:** none

## Install

Install from the Eva Market catalog entry (when published) or copy the plugin
directory into `$HERMES_HOME/plugins/bikeshare-desk` and enable it with
`eva plugins enable bikeshare-desk`. The plugin CLI is registered as `eva bikeshare …`
(root `bikeshare`; no conflict with built-in Eva commands).

## Tools

All handlers return a dict on success and `hermes_sdk.ToolError` (never raise) on
failure; CLI failures exit `1` with `✗ …`.

### `bikeshare_status`

No arguments; **no network**. Returns `{ok, plugin, version, keyless, verified_date,
coverage, cities, cache, timeout_seconds, gbfs_docs, caveats, notes}`:
each city's key, name, operator, source (`gbfs` or `tfl`), discovery URL, observed
feed version, observed station count, observed TTL and notes; a cache/TTL note and
the caveat list.

### `bikeshare_cities`

No arguments; **no network**. Returns `{ok, count, verified_date, cities, note}` with
each supported city's key, name, operator, source, discovery URL, feed version,
stations observed, TTL observed, site URL, verification date and notes.

### `bikeshare_stations`

Arguments (pydantic `ToolParams`, strict, extra keys rejected):

| Argument | Type | Meaning |
|---|---|---|
| `city` | str, required | `nyc`, `toronto`, `montreal`, `chicago`, `vancouver`, `london` (aliases `van`, `mtl`, `chi`, `ldn`, `bixi`, `divvy`, `mobi` … accepted) |
| `query` | str, optional | Case-insensitive substring match on station name |
| `lat`, `lon` | float, optional | Decimal degrees; both required together. Adds `distance_m` and sorts nearest-first |
| `radius_m` | int, optional | 1–100000 metres; requires `lat`/`lon`; filters to stations within the radius |
| `limit` | int, optional | 1–30, default 10; larger values are clamped to 30 |

Live fetch: the city's GBFS discovery file (`gbfs.json`), `station_information`,
`station_status` (plus `vehicle_types` when e-bike counts need it) or, for London,
the full TfL `/BikePoint/` list. Stations are joined by `station_id`.

Returns `{ok, city, city_name, operator, source, feed_version, query, lat, lon,
radius_m, limit, count, matched, stations, feed_ttl_seconds, feed_last_updated,
ebikes_source, retrieved_at, note}` (plus `empty_note` when nothing matched).
`matched` counts stations after query/radius filters and before `limit`.

Each normalized station:

```json
{
  "city": "nyc",
  "station_id": "0b613329-b8c8-4b8c-ad40-79952aa41157",
  "name": "1 Ave & E 110 St",
  "lat": 40.7923272,
  "lon": -73.9383,
  "bikes_available": 13,
  "ebikes_available": 10,
  "docks_available": 12,
  "capacity": 25,
  "renting": true,
  "returning": true,
  "last_reported": "2027-01-02T17:38:04Z",
  "distance_m": 147
}
```

Optional fields are omitted when the feed does not report them (`distance_m` only
with `lat`/`lon`). `last_reported` is ISO 8601 UTC.

### `bikeshare_station`

Arguments: `city` (required), `station_id` (required; from `bikeshare_stations`).
London accepts `BikePoints_1` or the bare number `1`. GBFS station ids are
case-sensitive. Returns `{ok, city, city_name, operator, source, feed_version,
station, retrieved_at, note}` plus `feed_ttl_seconds`, `feed_last_updated` and
`ebikes_source` for GBFS cities. Unknown station/TfL id → `ToolError not_found`.

### ToolError reasons

`unknown_city`, `invalid_coordinates`, `invalid_radius`, `invalid_limit`,
`invalid_station_id`, `not_found`, `network`, `http`, `rate_limited`, `auth_failed`,
`bad_request`, `bad_upstream_response`, `too_large`, `error`.

## CLI

```text
eva bikeshare status [--json]
eva bikeshare cities [--json]
eva bikeshare stations --city CITY [--query TEXT] [--lat LAT --lon LON]
                        [--radius-m M] [--limit N] [--json]
eva bikeshare station --city CITY --station-id ID [--json]
```

Examples:

```bash
eva bikeshare stations --city nyc --query "Union" --limit 5
eva bikeshare stations --city nyc --lat 40.7359 --lon -73.9911 --radius-m 800 --json
eva bikeshare station --city london --station-id BikePoints_1 --json
```

## Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 15 | Per-request HTTP timeout (clamped 1–120) |

Set with `eva config set --force plugins.entries.bikeshare-desk.settings.request_timeout_seconds 20`.

## Verified sources (live 2027-01-02)

| City key | System / operator | Source | Verified discovery / endpoint | Feed version | Stations observed |
|---|---|---|---|---|---|
| `nyc` | Citi Bike / Lyft | GBFS | `https://gbfs.citibikenyc.com/gbfs/gbfs.json` → feeds on `gbfs.lyft.com/gbfs/1.1/bkn/en/` | 1.1 | 2,520 |
| `toronto` | Bike Share Toronto / Toronto Parking Authority | GBFS | `https://tor.publicbikesystem.net/customer/gbfs/v2/gbfs.json` (feed URLs have no `.json` suffix; HTTP 200 JSON) | 2.3 | 1,092 |
| `montreal` | BIXI / BIXI Montréal | GBFS | `https://gbfs.velobixi.com/gbfs/gbfs.json` → `/gbfs/en/station_*.json` | discovery omits version | 262 |
| `chicago` | Divvy / Lyft | GBFS | `https://gbfs.divvybikes.com/gbfs/gbfs.json` → feeds on `gbfs.lyft.com/gbfs/1.1/chi/en/` | 1.1 | 2,097 |
| `vancouver` | Mobi by Rogers / Vancouver Bike Share | GBFS | `https://gbfs.kappa.fifteen.eu/gbfs/2.2/mobi/en/gbfs.json` | 2.2 | 262 |
| `london` | Santander Cycles / Transport for London | TfL BikePoint API | `https://api.tfl.gov.uk/BikePoint/` (~2.15 MB JSON), `/BikePoint/{id}`, `/BikePoint/Search?query=` | TfL BikePoint API | 792 |

Feed shapes handled: GBFS v1.0 list discovery, v1.1 language-map discovery, v2/v3
`data.feeds`; int or boolean `is_installed`/`is_renting`/`is_returning`; e-bike counts
from `num_ebikes_available` where present, otherwise derived from
`vehicle_types_available` + the `vehicle_types` feed (`electric_assist`/`electric`
bicycles; standing scooters excluded). TfL: `NbBikes` → `bikes_available`,
`NbEBikes` → `ebikes_available`, `NbEmptyDocks` → `docks_available`, `NbDocks` →
`capacity`, `renting`/`returning` = `Installed && !Locked`, `last_reported` = latest
`additionalProperties.modified`.

Observed GBFS `ttl`: NYC 60 s, Toronto 3–9 s, Montréal 10 s, Chicago 60 s,
Vancouver 60 s. Feed URLs returned from discovery are restricted to plain HTTPS on
public hostnames (no literal IPs, credentials or non-443 ports).

## Caveats

- **Availability changes minute by minute.** Counts are a snapshot at fetch time;
  never promise a bike or dock will be there on arrival.
- **E-bike fields are optional.** When a feed does not report e-bikes for a station,
  `ebikes_available` is omitted rather than guessed. Legacy GBFS 1.1 feeds may count
  e-bikes inside `num_bikes_available`.
- **Third-party operator data.** Citi Bike and Divvy are Lyft systems, Bike Share
  Toronto is run by Toronto Parking Authority, BIXI by BIXI Montréal, Mobi by
  Vancouver Bike Share (Fifteen), London by TfL. Fields, coverage and station ids
  change without notice; feeds can lag.
- **Montréal:** the discovery response has no `version` field (`feed_version: null`).
- **Vancouver:** the older `https://vancouver-gbfs.smoove.pro/gbfs/gbfs.json` host
  failed TLS hostname verification on 2027-01-02 (certificate subject mismatch) and
  is not used; the verified `gbfs.kappa.fifteen.eu` discovery is.
- **London:** `/BikePoint/Search?query=` returns places without occupancy counts, so
  station listings use the full `/BikePoint/` list (~2.15 MB). TfL has no GBFS feed
  for Santander Cycles; capacity is dock count (`NbDocks`).
- **No cache / no polling:** every live call fetches discovery + station feeds.
  Respect the feed `ttl` and do not poll in a tight loop. A feed failure is returned
  as a `ToolError`; stale data is never served.
- **Not covered:** free-floating e-scooters, trip planning, routing, reservations,
  rider accounts or payments.

## Disclosure

Outbound requests go only over HTTPS GET to the operator GBFS hosts listed above and
`api.tfl.gov.uk` (fixed URLs; feed URLs must be HTTPS and are validated before use).
No API key, cookies, telemetry, subprocesses, extra Python dependencies or local
files. `bikeshare_status` and `bikeshare_cities` make no network requests.

## Tests

Offline suite (fake fetcher + monkeypatched `urllib.request.urlopen`):

```bash
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/bikeshare-desk/tests -q
```

Platforms: pure Python stdlib + `hermes_sdk`/pydantic; runs on NetBSD, FreeBSD,
Linux, macOS and Windows.
