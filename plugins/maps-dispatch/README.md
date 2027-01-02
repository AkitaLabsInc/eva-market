# Maps Dispatch

Mapbox geocoding and driving directions for Eva — a first-party plugin in the
`AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `maps-dispatch`): `maps_status`, `maps_geocode`, `maps_route`
- **CLI**: `eva maps-dispatch status | geocode QUERY | route ORIGIN DESTINATION`
- **Provider**: Mapbox geocoding v5 and directions v5 (driving)
- **Requires**: Eva `>=1.1.0`; Python standard library only

## Install

```bash
eva plugins install maps-dispatch --enable
```

Provide a Mapbox access token (public `pk.` or secret `sk.` token with geocoding and
directions scopes):

```bash
export MAPBOX_TOKEN="pk...."
# or
eva config set --force plugins.entries.maps-dispatch.settings.mapbox_token "pk...."
```

## Tools

### `maps_status`

No arguments. Returns whether a token is configured, never the token itself:

```json
{
  "ok": true,
  "configured": true,
  "token_present": true,
  "token_source": "env:MAPBOX_TOKEN",
  "services": ["geocoding", "directions"],
  "profile": "driving",
  "default_geocode_limit": 5,
  "max_geocode_limit": 10,
  "request_timeout_seconds": 15,
  "endpoints": {"geocoding": "https://api.mapbox.com/geocoding/v5/mapbox.places/{encoded-query}.json", "directions": "https://api.mapbox.com/directions/v5/mapbox/driving/{lon1,lat1;lon2,lat2}"},
  "privacy": "…"
}
```

`token_source` is `settings.mapbox_token`, `env:MAPBOX_TOKEN`,
`env:MAPBOX_ACCESS_TOKEN`, `secrets:<NAME>` or `null`.

### `maps_geocode`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string | required | Place name or address |
| `limit` | int 1–10 | `5` | Maximum places |

Calls `GET https://api.mapbox.com/geocoding/v5/mapbox.places/{url-encoded query}.json?access_token=<token>&limit=<n>`
and normalizes Mapbox's `[lon, lat]` centre into explicit `lat`/`lon`:

```json
{
  "ok": true,
  "query": "Toronto City Hall",
  "count": 1,
  "places": [
    {
      "id": "place.152780",
      "name": "Toronto",
      "full_name": "Toronto, Ontario, Canada",
      "address": "City Hall",
      "lat": 43.6532,
      "lon": -79.3832,
      "place_type": ["place"],
      "relevance": 0.99
    }
  ],
  "provider": "Mapbox Geocoding"
}
```

Malformed features are skipped; an empty `features` list returns `count: 0`. Blank
queries, invalid limits, a missing token and provider errors return a `ToolError` with a
`reason` (`missing_token`, `invalid_argument`, `invalid_limit`, `auth`, `rate_limited`,
`http_error`, `network_error`, `invalid_response`).

### `maps_route`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `origin` | string | required | `lat,lon` (latitude first) or place name/address |
| `destination` | string | required | `lat,lon` (latitude first) or place name/address |

Place names are geocoded with Mapbox top-1; `'lat,lon'` strings are parsed directly
(range-checked: lat −90..90, lon −180..180). Calls
`GET https://api.mapbox.com/directions/v5/mapbox/driving/{lon1,lat1;lon2,lat2}?access_token=<token>&geometries=geojson&overview=false`.

```json
{
  "ok": true,
  "profile": "driving",
  "origin": {"input": "43.6532,-79.3832", "name": "43.6532,-79.3832", "lat": 43.6532, "lon": -79.3832, "resolved": "coordinates"},
  "destination": {"input": "Toronto", "name": "Toronto, Ontario, Canada", "lat": 43.6532, "lon": -79.3832, "resolved": "geocoded", "place_id": "place.152780", "place_type": ["place"]},
  "distance_km": 12.35,
  "duration_min": 14.8,
  "distance_m": 12345.6,
  "duration_s": 890.1,
  "geometry": null,
  "provider": "Mapbox Directions"
}
```

`geometry` is `null` because `overview=false` (no route GeoJSON is requested). Driving
profile only; no live-traffic durations are requested. Errors: `missing_token`,
`invalid_argument`, `invalid_coordinates`, `place_not_found` (message names origin or
destination), `no_route`, provider errors and `invalid_response`.

## CLI

```bash
eva maps-dispatch                                             # usage
eva maps-dispatch status [--json]
eva maps-dispatch geocode "Toronto City Hall" [--limit 3] [--json]
eva maps-dispatch route "43.6532,-79.3832" "45.5017,-73.5673" [--json]
```

The top-level command is `maps-dispatch` to avoid clashing with other CLI commands.
Errors exit `1` with an `✗ …` line.

## Settings and token

| Setting | Default | Meaning |
|---|---|---|
| `mapbox_token` | `""` | Mapbox access token (read first; prefer `MAPBOX_TOKEN`) |
| `request_timeout_seconds` | `15` | Per-request timeout (5–120) |

Token resolution order: plugin setting → `MAPBOX_TOKEN` → `MAPBOX_ACCESS_TOKEN` →
profile declared secrets. The token is never logged, returned by status or echoed in
errors. A missing token is a `ToolError` (`missing_token`). Plugin settings live in
`config.yaml` in plain text — prefer the environment variable or profile `.env` secret
for credentials.

## Data source, privacy and disclosure

- **Network**: read-only HTTPS GETs to `api.mapbox.com` only, via stdlib `urllib` with
  explicit timeout and body cap. No telemetry, no subprocesses, no background jobs, no
  self-updating, nothing written to disk.
- **Data sent**: the query text, coordinates and access token are sent to Mapbox only
  when a tool is called.
- **Terms**: Mapbox requires a valid token, imposes rate/quota limits and requires
  attribution for Mapbox data and directions. Review the Mapbox terms of service and
  attribution requirements before using results in an app or publication. Tokens with
  URL restrictions may reject these server-side calls.
- **Accuracy**: geocoding can be ambiguous or stale; confirm resolved endpoints before
  travel decisions. Directions are Mapbox estimates (no live traffic requested) and are
  not a substitute for navigation or local conditions.

## Tests

Fully offline (fake fetcher replaces `store.fetch_json`, `urllib.request.urlopen` is
monkeypatched for transport tests; no network, no subprocesses):

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/maps-dispatch/tests -q
```

Coverage: manifest/CLI registration, token source precedence and no-leak checks, geocode
URL/query/normalization and malformed features, route coordinate/geocode flows, place
not found, coordinate range checks, no-route and provider errors, redaction, `ToolError`
returns, TestHost tool calls and CLI output/exit codes.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS, Windows,
FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object and tool declarations |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Token resolution, Mapbox geocoding/directions, normalization, stdlib HTTP |
| `cli.py` | `eva maps-dispatch …` formatting |
| `tests/` | Offline tests and test support module |
