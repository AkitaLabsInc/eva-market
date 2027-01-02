# Flightradar (Eva plugin)

Live aircraft tracking for Eva from free, keyless **community ADS-B** feeds: aircraft near a
point, inside a bounding box, by ICAO hex / callsign / registration, military-flagged
aircraft, and traffic around an airport code — with honest source labels, caching and
fallbacks.

> **Disclosure.** adsb.lol and OpenSky are volunteer-run community ADS-B networks with
> uneven coverage: aircraft can be missing, delayed, stale or misattributed, and whole
> regions can have no receivers at all. Nothing here is for operational, navigation,
> emergency, or safety use. No FlightRadar24 API or data is used — FlightRadar24's API is
> not free.

## Install

```bash
eva plugins install flightradar
```

## Tools (`flights` toolset)

| Tool | Arguments | Returns |
|---|---|---|
| `flights_near` | `lat`, `lon`, `radius_km` (default 50, max 463), `limit` (default 25, max 200), `source` (`auto`/`adsb.lol`/`opensky`, default `auto`) | Aircraft within a radius of a point, nearest first |
| `flights_box` | `lamin`, `lomin`, `lamax`, `lomax`, `limit` (default 50, max 200), `source` | Aircraft inside a lat/lon box, sorted by distance from the box centre |
| `flight_lookup` | exactly one of `hex` (6 hex chars), `callsign`, or `registration`; optional `provider` (`adsb`/`opensky`/`auto`, default from the `flight_provider` setting = `adsb`) | Live aircraft matching an identifier; empty is a normal result (`found: false`) |
| `flights_military` | optional `lat` + `lon` + `radius_km` (default 100), `limit` (default 50, max 200) | Military-flagged aircraft worldwide, or filtered to a circle |
| `flight_airport` | `airport` (IATA or ICAO code), `radius_km` (default 15, max 463), `limit` (default 25, max 200), `source` | Airport metadata plus aircraft around it |

### Result envelope

Every tool returns:

```json
{
  "query": {"lat": 51.3, "lon": -0.5, "radius_km": 50.0, "radius_nm": 27, "limit": 25, "source_requested": "auto"},
  "count": 5, "matched": 5, "total_reported": 8, "truncated": false, "limit": 25,
  "aircraft": [ ... ],
  "source": "adsb.lol",
  "source_time": "2027-01-01T22:31:19Z",
  "fetched_at": "2027-01-01T22:30:00Z",
  "cached": false,
  "rate_limit_remaining": null,
  "notes": [],
  "disclosure": "Community ADS-B feeds (adsb.lol and OpenSky; not FlightRadar24). ..."
}
```

- `count` — rows in `aircraft`; `matched` — rows that met the query before `limit`;
  `truncated` — `matched > count`.
- `total_reported` — the source's own count before local crops/limit (adsb.lol's `total`
  field, or the number of OpenSky state vectors returned for the box).
- `source` — which feed answered this result (`adsb.lol` or `opensky`); `notes` records
  fallbacks, OAuth warnings and source caveats.
- `source_time` — the snapshot timestamp reported by the source; `fetched_at` — when this
  plugin fetched it (UTC ISO). `cached: true` means a local cache copy within the TTL.
- `flight_airport` adds `airport` (`icao`, `iata`, `name`, `city`, `country`, `lat`, `lon`,
  `elevation_ft`, `matched_code`, `code_kind`); `flight_lookup` adds `found`.
- `flights_box` query includes the box centre used for `distance_km` / `bearing_deg`.

### Aircraft record

```json
{
  "hex": "406a95", "callsign": "EZY87TH", "registration": "G-EZWU", "aircraft_type": "A320",
  "category": "A3", "lat": 51.15033, "lon": -0.53595,
  "alt_baro_ft": 19000, "alt_geom_ft": 18050, "on_ground": false,
  "ground_speed_kt": 341.7, "track_deg": 22.4, "vertical_rate_fpm": -640,
  "squawk": "1234", "emergency": null, "military": false, "spi": false,
  "origin_country": null, "seen_pos_seconds": 0.03, "seen_seconds": 0.1,
  "position_source": "adsb_icao", "source": "adsb.lol",
  "distance_km": 16.83, "bearing_deg": 188.6
}
```

Fields a source does not publish are `null`. OpenSky state vectors carry no registration,
aircraft type, category or emergency field (`origin_country` is OpenSky-only). OpenSky
altitudes (metres), speeds (m/s) and vertical rates (m/s) are converted to feet, knots and
ft/min. adsb.lol `alt_baro: "ground"` becomes `alt_baro_ft: null, on_ground: true`.
`distance_km` and `bearing_deg` are relative to the requested point (near / airport /
military radius filter) or the box centre (box). Records without a current position are
excluded from near/box/airport queries and military radius filters, but still returned by
`flight_lookup` and the worldwide `flights_military` listing.

## CLI

```bash
eva flightradar near 51.47 -0.46 --radius-km 25
eva flightradar near 51.47 -0.46 --source opensky --limit 40
eva flightradar box 51.2 -0.7 51.5 0.0
eva flightradar lookup 406947
eva flightradar lookup 406947 --provider opensky
eva flightradar lookup G-STBG            # hyphen -> registration
eva flightradar lookup N12345 --kind registration
eva flightradar lookup BAW15 --provider auto   # adsb.lol first, OpenSky on failure
eva flightradar military --lat 51.3 --lon -0.2 --radius-km 100
eva flightradar airport LHR
eva flightradar airport EGLL --radius-km 25
```

`lookup --kind auto` treats 6 hex characters as a hex address, values with a hyphen as a
registration, and everything else as a callsign; use `--kind` when a registration has no
hyphen (e.g. `N12345`).

## Sources, limits and fallback

| Query | Primary | Fallback | Why |
|---|---|---|---|
| Point / airport | adsb.lol `/v2/point/{lat}/{lon}/{radius_nm}` | OpenSky `/api/states/all` bbox around the circle | adsb.lol has no box endpoint; OpenSky needs a box so a circle is approximated and cropped with haversine |
| Box | OpenSky `/api/states/all?lamin=..&lomin=..&lamax=..&lomax=..` | adsb.lol point query at the box centre, only if the enclosing circle is ≤ 250 nm | OpenSky supports arbitrary boxes; adsb.lol is capped at 250 nm |
| Lookup | adsb.lol `/v2/hex`, `/v2/callsign`, `/v2/reg` (or `provider="opensky"`) | `provider="auto"`: adsb.lol first, OpenSky on failure | OpenSky supports hex lookups with `/api/states/all?icao24=...`; callsign lookups scan all state vectors; OpenSky has no registration field, so registration lookups stay adsb.lol-only |
| Military | adsb.lol `/v2/mil` | none | OpenSky has no military flag |

- `source="auto"` applies the table above; forcing `adsb.lol` or `opensky` disables the
  fallback and surfaces that source's error. A box too large for adsb.lol (`source="auto"`
  with OpenSky failing, or forced `adsb.lol`) returns a clear error. `flight_lookup` is
  different: it takes `provider="adsb"|"opensky"|"auto"` (default `adsb`, or the
  `flight_provider` setting when the argument is omitted) because its original behaviour
  was adsb.lol-only. With `provider="opensky"`, a `hex` lookup sends
  `/api/states/all?icao24=<hex>`; a `callsign` lookup fetches the whole current state
  snapshot and filters locally (OpenSky has no callsign parameter — a larger request and
  more credits); `registration` returns `unsupported_lookup` because OpenSky state vectors
  carry no registration. `provider="auto"` retries with OpenSky only for `hex`/`callsign`
  failures, and a registration auto-fallback fails with a note that OpenSky cannot help.
  `source_time` is OpenSky's snapshot `time`; `rate_limit_remaining` comes from
  `X-Rate-Limit-Remaining`.
- **adsb.lol**: anonymous access is limited to 500 requests/day per IP; an optional key
  raises the tier (1,000/day adhoc, 7,200/day feeder). `/v2/point` takes an integer radius
  in nautical miles (1–250), so requested km are rounded up to the next nm and results are
  cropped back to the exact requested km. Over-quota answers are `429` with `Retry-After`;
  these are reported as `rate_limited` with `retry_after_seconds`, never retried in a loop.
- **OpenSky**: anonymous access is 400 credits/day (per-IP); OAuth client credentials raise
  it to 4,000/day (standard account). `/states/all` costs 1–4 credits by box area (≤ 25 sq°
  = 1 credit); anonymous state vectors have 10-second resolution. Exhausted quota returns
  `429` with `X-Rate-Limit-Retry-After-Seconds`. `rate_limit_remaining` in results reports
  `X-Rate-Limit-Remaining` when OpenSky answered. OAuth tokens expire after 30 minutes; a
  `401` triggers one token refresh + retry.
- Ours is a polite client: one request at a time per host with `min_request_interval_ms`
  pacing, one retry for transient 502/503/504/network failures, and a short-TTL cache.

## Optional keys and secrets

Everything works without any key. These are optional and stored in the profile `.env`
through Eva's declared `optional_env` secrets; they are never logged, echoed, or included
in error text.

| Env var | Purpose |
|---|---|
| `EVA_OPENSKY_CLIENT_ID` | OpenSky OAuth2 client id (client-credentials flow; raises OpenSky credits 400 → 4,000/day) |
| `EVA_OPENSKY_CLIENT_SECRET` | OpenSky OAuth2 client secret paired with the id (never sent anywhere except `auth.opensky-network.org/token`) |
| `EVA_ADSB_LOL_API_KEY` | adsb.lol API key, sent only to `api.adsb.lol` as `x-api-key` |

Set them with Eva's optional-env prompt on enable, `eva config get/set` secret prompts
(`eva config set --prompt`), or directly in the profile `.env`. If only one OpenSky
credential is set, or the token request fails, the plugin falls back to anonymous OpenSky
access and says so in `notes`.

**Optional OpenSky Basic auth (legacy).** The plugin settings `opensky_username` and
`opensky_password` send HTTP Basic auth to `opensky-network.org` when no OAuth2 token is
available. OpenSky's current REST documentation says Basic auth is deprecated and only
older accounts still accept it; new accounts should use OAuth2 client credentials above.
Set them with `eva config set --force plugins.entries.flightradar.settings.opensky_username alice`
and the matching `opensky_password`; if only one is set, the plugin stays anonymous and
notes the half-configuration. The password is never included in results or error text and
is redacted when `services.redaction` covers it.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `flight_provider` | `adsb` | Default provider for `flight_lookup` when its `provider` argument is omitted: `adsb` (adsb.lol only, original behaviour), `opensky` (OpenSky state vectors) or `auto` (adsb.lol first, OpenSky on failure). Invalid values fall back to `adsb`. |
| `opensky_username` | `""` | Optional OpenSky username for legacy HTTP Basic auth (only sent when both username and password are set and no OAuth token is available). |
| `opensky_password` | `""` | Optional OpenSky password paired with `opensky_username`; never logged or echoed. |
| `cache_ttl_seconds` | `15` | Seconds a query result is reused from the local SQLite cache (0–3600; `0` disables caching) |
| `min_request_interval_ms` | `1000` | Minimum milliseconds between requests to the same upstream host (0–60000) |
| `request_timeout_seconds` | `15` | Per-request HTTP timeout (5–60) |

Cache entries are keyed by the full canonical query (coordinates/box/identifier, radius,
limit, requested source). Only fresh entries are served; an expired entry is refetched (no
stale positions are returned). Cache failures are logged once and ignored.

## Airport data

Around 3,264 airport codes resolve locally from `data/airports.json.gz`, derived from the
public-domain [OurAirports](https://ourairports.com/data/) dataset (snapshot 2027-01-01):
every large airport plus every medium airport with scheduled service and an IATA code,
with ICAO, IATA, name, city, country, coordinates and elevation. No network request is made
to resolve an airport code; unknown codes return a `not_found` error suggesting
`flights_near` with coordinates. The bundled table covers commercial airports — small
airstrips and heliports are not included.

## Data sources and disclosure

- **Hosts contacted:** `api.adsb.lol` (all `/v2/*` queries), `opensky-network.org`
  (`/api/states/all`), and — only when OpenSky client credentials are configured —
  `auth.opensky-network.org` (OAuth2 token). No other hosts are contacted; airport lookups
  read the bundled file and make no request.
- **What is sent:** only the coordinates, bounding box, callsign, hex or registration you
  ask for. No account identifiers, device ids, telemetry or analytics. Credentials travel in
  headers/body straight to those hosts only (OAuth2 token request to
  `auth.opensky-network.org`; legacy Basic auth header to `opensky-network.org` only).
- **Files written:** one SQLite cache, `cache.sqlite3`, under the plugin data directory
  (`services.data_dir`). Nothing else is written; no logs of queries.
- **No subprocesses, no telemetry, no background work, no self-updating.**
- **Licences/attribution:** adsb.lol publishes its API and data under ODbL 1.0
  (https://opendatacommons.org/licenses/odbl/); OpenSky data is provided under OpenSky's
  terms; airport coordinates derive from OurAirports (public domain). This plugin is not
  affiliated with adsb.lol, OpenSky, OurAirports, or FlightRadar24.
- **Accuracy:** community ADS-B is crowdsourced. Coverage is sparse over oceans, parts of
  Africa/South America/Asia and at low altitude; positions are receiver-dependent and may
  lag. Military marking comes from adsb.lol's database flag (`dbFlags` bit 1) and is
  incomplete. **Not for operational, navigation, emergency, or safety use.**

## Tests

Offline suite (115 tests; `services.http` is stubbed with documented-shape fixtures for
adsb.lol v2 and OpenSky):

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python "$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)" \
  python -m pytest /srv/eva-market/plugins/flightradar/tests -q
```

## Platform notes

Pure Python standard library plus the Eva SDK (`hermes_sdk`) and pydantic (already part of
Eva). No compiled or third-party dependencies; tests run offline on NetBSD, FreeBSD,
Linux and Adamantium. All HTTP goes through Eva's HostPolicy-checked
`services.http.request`; the only external file is the bundled gzip JSON airport table.
