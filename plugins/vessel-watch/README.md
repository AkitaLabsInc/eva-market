# vessel-watch

Eva plugin `vessel-watch` — AIS vessel lookup and area watch through the
MarineTraffic AIS Data API (Kpler) at `https://services.marinetraffic.com/api`.

- **Tools** (toolset `vessel`): `vessel_status`, `vessel_lookup`, `vessel_nearby`
- **CLI**: `eva vessel status | lookup | nearby`
- **Paid API**: a MarineTraffic API key (40-character hex, paid plan) is required
  for lookups and area queries; `vessel_status` works without one and reports
  `configured: false`.
- **Runtime**: production code is standard-library `urllib` only — read-only HTTPS
  GETs to `services.marinetraffic.com`, per-request timeout, response size cap. No
  telemetry, no subprocesses, no extra dependencies, nothing written to disk.

## Install and key setup

Install the plugin (`eva plugins install vessel-watch --enable` once published, or
copy this directory into `$HERMES_HOME/plugins/vessel-watch` and enable it).

Provide a key in either place:

1. **Plugin setting** `marinetraffic_api_key` (in `plugins.entries.vessel-watch.settings`):
   `eva config set --force plugins.entries.vessel-watch.settings.marinetraffic_api_key <key>`
2. **Environment / profile secret** `MARINETRAFFIC_API_KEY` (declared in
   `plugin.yaml` as `optional_env`, stored in the profile `.env`).

The setting wins over the environment variable, which wins over profile secrets.
The key is sent in the URL path because MarineTraffic's API requires it there; it
is sent only to `services.marinetraffic.com`, is never logged, echoed or returned
by tools/CLI, and is redacted from error messages.

### Settings

| Setting | Type | Default | Notes |
|---|---|---|---|
| `marinetraffic_api_key` | str | `""` | MarineTraffic AIS API key (40-char hex). Empty → `MARINETRAFFIC_API_KEY` env/secret is used. Never returned. |
| `request_timeout_seconds` | int | `15` | Per-request HTTP timeout, clamped to 5–60. |
| `max_limit` | int | `25` | Upper bound on vessels returned per call and positions fetched per name search, clamped to 1–50. Requests above it are clamped to it. |

## Tools

### `vessel_status`

No arguments. Returns:

```
{ok, configured, api_key_source, provider, paid_api, endpoints, limits,
 request_timeout_seconds, docs_url, verified_against, notes}
```

`configured` is `true` when a key is found; `api_key_source` is
`settings.marinetraffic_api_key`, `env:MARINETRAFFIC_API_KEY`,
`secrets:MARINETRAFFIC_API_KEY` or `null`. `notes` carries the paid-API,
endpoint-verification and AIS-coverage caveats. The key itself is never included.

### `vessel_lookup`

| Argument | Type | Default | Description |
|---|---|---|---|
| `query` | str | required | Vessel name (≥ 3 chars), 7-digit IMO or 9-digit MMSI. Labels like `IMO 9241061` / `MMSI 310627000` are accepted. |
| `kind` | `auto\|name\|mmsi\|imo` | `auto` | Auto detects 7-digit IMO, 9-digit MMSI and IMO/MMSI labels; otherwise treats the query as a name. |
| `limit` | int | `5` | Max vessels returned and position requests made (1–50; clamped by `max_limit`). |
| `timespan_minutes` | int? | `null` | Max position age in minutes (1–2880); omitted → API default (5 minutes). |
| `include_position` | bool | `true` | Fetch the latest position for each match (one extra request per vessel). Set `false` to return search identities only. |

Flow: `shipsearch` by `shipname`, `mmsi` or `imo`, then for each returned match
(up to `limit`) `exportvessel` v6 by `shipid` (falling back to `mmsi`/`imo` when
the search row has no `SHIP_ID`). A name lookup therefore costs **1 + N** API
requests with positions enabled.

Returns:

```
{ok, found, query: {kind, value}, count, matched, truncated, limit,
 include_position, vessels, notes, provider, disclosure}
```

`matched` is the number of search results before `limit`; `truncated` is true when
more existed. `found: false` with an empty `vessels` list means the search returned
nothing — it is not proof the vessel does not exist. If a per-vessel position
request fails with a provider error, the identity row is still returned with
`lat`/`lon` null and a note; auth, rate-limit and network errors abort the call
and return a `ToolError`.

### `vessel_nearby`

| Argument | Type | Default | Description |
|---|---|---|---|
| `lamin`, `lomin`, `lamax`, `lomax` | float? | `null` | Bounding box bounds. All four required together; `lamin < lamax`, `lomin < lomax`; no antimeridian crossing. |
| `lat`, `lon` | float? | `null` | Centre for a radius search; both required together, no bbox mixed in. |
| `radius_km` | float? | `null` (25 in radius mode) | 1–250 km; converted to a lat/lon bounding box around `lat`/`lon`. |
| `limit` | int | `25` | Max vessels, nearest first (1–50; clamped by `max_limit`). |
| `timespan_minutes` | int? | `null` | Max position age in minutes (1–2880); omitted → API default (5 minutes). |

A radius is converted to a bounding box (`dlat = radius/111.32°`,
`dlon = radius/(111.32°·cos(lat))`); it is a box, not a circle, and a radius whose
box would cross the antimeridian (or a pole) is rejected. The query uses the
documented **legacy** `exportvessels` v8 dynamic bounding-box service with
`msgtype=extended`.

Returns:

```
{ok, query: {mode, lat?, lon?, radius_km?, lamin, lomin, lamax, lomax,
             timespan_minutes, limit}, count, matched, truncated, limit,
 vessels, notes, provider, disclosure}
```

Vessels are the normalized shape below plus `distance_km` from the centre (the
point, or the bounding-box centre), sorted nearest first and cut to `limit`. Rows
without a usable position are skipped and counted in `notes`. `matched` is the
number of positioned vessels before `limit`.

### Normalized vessel fields

Every vessel row has these keys; unavailable values are `null`.

| Field | Source / conversion |
|---|---|
| `mmsi`, `imo`, `name` | `MMSI`, `IMO` (`"0"` → null), `SHIPNAME`; search identity preferred, position fills gaps. |
| `flag`, `country`, `type` | `FLAG`, `COUNTRY`/`SHIP_COUNTRY`, `TYPE_NAME` (or `AIS_TYPE_SUMMARY`). |
| `ship_id`, `callsign` | MarineTraffic `SHIP_ID` (used for the position request) and `CALLSIGN`. |
| `lat`, `lon` | `LAT`, `LON` as decimal degrees (invalid/out-of-range → null). |
| `speed` | `SPEED` converted from MarineTraffic's knots × 10 to knots, 1 decimal (e.g. `"42"` → `4.2`). |
| `course`, `heading` | `COURSE` (0–360) and `HEADING` (0–359) degrees; sentinel values (`-1`, `511`) → null. |
| `destination`, `eta` | `DESTINATION`, `ETA`. |
| `nav_status`, `last_seen`, `position_source` | `STATUS`, `TIMESTAMP` (provider UTC string), `DSRC` (`TER`/`SAT`/`ROAM`). |
| `marinetraffic_url` | `MT_URL` when it is an http(s) URL. |
| `distance_km` | `vessel_nearby` only; haversine distance from the query centre, rounded to 0.1 km. |

Errors are returned as `ToolError` (never raised) with scalar details: `reason`
(`missing_api_key`, `invalid_arguments`, `auth`, `forbidden`, `rate_limited`,
`http_error`, `network_error`, `provider_error`, `invalid_response`,
`response_too_large`), plus `status`, `code` and `retry_after_seconds` when known.
CLI failures print `✗ …` and exit with status 1.

## CLI

```
eva vessel status [--json]
eva vessel lookup QUERY [--kind auto|name|mmsi|imo] [--limit N]
                       [--timespan-minutes N] [--no-position] [--json]
eva vessel nearby LAMIN LOMIN LAMAX LOMAX [--limit N]
                  [--timespan-minutes N] [--json]
eva vessel nearby --lat LAT --lon LON [--radius-km KM] [--limit N]
                  [--timespan-minutes N] [--json]
```

Examples:

```
eva vessel status
eva vessel lookup "Queen Mary 2"
eva vessel lookup "IMO 9241061" --limit 3 --json
eva vessel lookup "310627000" --no-position
eva vessel nearby 50.3 -3.6 50.7 -3.2 --limit 10
eva vessel nearby --lat 50.5 --lon -3.4 --radius-km 25
```

## Data sources and endpoint verification

Reference: **MarineTraffic AIS Data API Reference**, OpenAPI 3.0.2, published at
<https://servicedocs.marinetraffic.com/> (checked **2027-01-02**; base server
`https://services.marinetraffic.com/api`; API key in the path as `{api_key}`,
40-character hexadecimal). The older `marinetraffic.com/en/ais-api-services/...`
documentation page now redirects to Kpler's product page.

| Capability | Endpoint used | Documentation status | Live status |
|---|---|---|---|
| Vessel search by name | `GET /api/shipsearch/{api_key}?shipname=…&protocol=jsono` | Verified in spec: "Search Vessel" → "Search Vessel by Name" (`shipsearch_`); first 100 active matches, exact matches first. | Route exists: invalid-key probe returned HTTP 401 `{"errors":[{"code":"10","detail":"SERVICE KEY NOT FOUND"}]}`. No authenticated success response observed. |
| Vessel search by IMO/MMSI | `GET /api/shipsearch/{api_key}?mmsi=…&protocol=jsono` or `?imo=…&protocol=jsono` | Verified in spec: "Search Vessel by Identifier" (`shipsearch`); spec notes multiple records may share an MMSI/IMO. | Same 401 probe only. |
| Single vessel position | `GET /api/exportvessel/{api_key}?v=6&shipid=…&protocol=jsono` | Verified in spec: tag "AIS API", "Single Vessel Positions" (`exportvessel_`), `v=6` latest according to the spec; `shipid` is listed as required but its description says `mmsi` or `imo` may be used instead. Legacy v5 also listed. | Same 401 probe only. |
| Vessels in a bounding box | `GET /api/exportvessels/{api_key}?v=8&MINLAT=…&MAXLAT=…&MINLON=…&MAXLON=…&msgtype=extended&protocol=jsono` | Verified in spec: tag "Vessel Positions (Legacy API)", "Vessel Positions in a Dynamic Bounding Box" (`exportvessels_____`); `v=8` latest per the parameter description. The spec warns that a newer endpoint exists at developers.kpler.com and requires Customer Success Manager access. | Same 401 probe only. |

Notes on verification:

- The current OpenAPI spec puts `v`, `protocol`, `shipname`/`mmsi`/`imo`,
  `MINLAT`… and `msgtype` in the **query string**; this plugin follows that shape.
  Unauthenticated probes of both the query-string form and the legacy path form
  (`/v:8/{key}/MINLAT:…/protocol:jsono`) returned the same 401 error body, so
  routing alone does not distinguish them.
- Response shapes and field names are taken from the spec's schemas and examples
  (`200_vd03_default` for search, `200_MTA030AD_single` for single-vessel
  positions, `200_ps06_extended` for the bounding box with `msgtype=extended`).
  The normalizer also tolerates a `{"DATA": [...]}` wrapper and lower-case keys.
- **Not exercised live**: no valid key was available, so a successful (HTTP 200)
  authenticated request, plan-specific permissions/errors and real rate-limit
  responses were not observed. The offline test suite uses fixtures only.
- Not implemented: the AIS API v9 global `/exportvessels` dump (cursor-paginated,
  1000–5000 vessels per page, no geographic filter), `/exportvessels-custom-area`
  (requires a preconfigured custom area, no raw coordinates), port-based queries
  (`/portcalls` needs a MarineTraffic port id; no port-name lookup endpoint is
  documented) and `vesselpositions`/`searchvessel` service names (not present in
  the current spec).

## Honest caveats

- **Paid API.** MarineTraffic AIS Data API is a paid commercial service from Kpler.
  A key under a plan is required; call frequency is contract-specific, and every
  key is technically capped at 100 total requests/minute. Name lookups cost
  `1 + N` requests with positions enabled. No key → `ToolError`
  (`missing_api_key`); `vessel_status` reports `configured: false`.
- **No fallback source.** Only MarineTraffic is queried; nothing is scraped from
  marinetraffic.com pages, and no other AIS provider is used.
- **AIS coverage gaps.** Terrestrial and satellite receiver coverage is uneven;
  positions can be stale, missing or misreported, MMSI/IMO can be shared or wrong,
  and a vessel may appear with no position inside the requested timespan. An empty
  result does **not** prove a vessel is absent.
- **Legacy area endpoint.** `vessel_nearby` depends on a documented legacy
  endpoint; if Kpler retires it or your plan does not include it, the call returns
  a `ToolError` with the provider's error detail.
- **Not for safety or operations.** Nothing here is for navigation,
  search-and-rescue, safety, dispatch or operational decisions.

## Disclosure

- Network: read-only HTTPS GET requests to `services.marinetraffic.com` only, made
  when `vessel_lookup`/`vessel_nearby` (or the CLI equivalents) run; the API key
  travels in the URL path as the provider requires and is redacted from errors.
- Files: nothing written to disk.
- Subprocesses: none. Telemetry: none. Extra dependencies: none.
- Tests run fully offline with a fake fetcher / monkeypatched `urllib.request.urlopen`.

## Tests

From the Eva checkout:

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/vessel-watch/tests -q
```

`tests/conftest.py` is the standard plugin-root guard; tests import helpers from
`tests/vessel_watch_test_support.py`.

## Platform notes

Pure Python standard library (`urllib`, `json`, `math`, `re`); works on NetBSD,
FreeBSD, Linux, macOS and Windows wherever Eva runs. No OS-specific commands.
