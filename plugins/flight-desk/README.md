# flight-desk

Eva plugin `flight-desk` — flight status lookup, airport boards and airport delays with
**FlightAware AeroAPI** as the primary provider and optional **Aviationstack** fallback.

- Tools (toolset `flight-desk`): `flight_desk_status`, `flightdesk_lookup`, `flight_board`,
  `flight_airport_delays`.
- CLI: `eva flight status | lookup | board | delays` (add `--json` for machine-readable output).

> **Tool name note**: `flightdesk_lookup` is also registered by the separate `flightradar`
> plugin. Eva skips a plugin tool whose name is already taken, so enable only one of the
> two plugins in a profile if you need `flightdesk_lookup` from `flight-desk`. The CLI names do
> not collide (`eva flight …` vs `eva flightradar …`).

## Settings and keys

Settings live under `plugins.entries.flight-desk.settings`:

| Setting | Default | Purpose |
| --- | --- | --- |
| `flightaware_api_key` | `""` | FlightAware AeroAPI key (sent as `x-apikey`); fallback env `FLIGHTAWARE_API_KEY`. |
| `aviationstack_api_key` | `""` | Optional Aviationstack key (sent as `access_key` query parameter); fallback env `AVIATIONSTACK_API_KEY`. |
| `request_timeout_seconds` | `20` | Per-request timeout (5–60). |

Keys come from plugin settings first, then profile secrets/environment. They are never
echoed in tool results, status output or errors; Aviationstack request URLs are never
included in errors because they carry `access_key`. Missing keys return `ToolError`
(`reason: missing_key`); CLI errors exit 1 with `✗ …`.

## Provider selection

- `provider` argument: `flightaware` or `aviationstack` (optional).
- When omitted: FlightAware is used if its key is set, otherwise Aviationstack if its key
  is set, otherwise `ToolError missing_key`.
- When both keys are configured and `provider` is omitted, a failed FlightAware request
  (network/HTTP/auth/not-found) is retried once with Aviationstack; the result includes
  `fallback_from: "flightaware"` and a key-redacted `fallback_error`. Explicit provider
  requests never fall back.
- `flight_airport_delays` is FlightAware-only; Aviationstack has no airport-delay
  endpoint. Explicitly requesting `aviationstack` returns
  `ToolError unsupported_provider`; with only an Aviationstack key the tool returns
  `missing_key` naming the required FlightAware key.

## Tools

### `flight_desk_status`

No network. Reports each provider's `configured` flag, key source (`settings` /
`environment`), base URL, endpoints and plan limits, `default_provider`,
`fallback_enabled` and timeout. No keys are shown.

### `flightdesk_lookup`

Parameters: `ident` (flight ident such as `AC101`/`ACA101`, registration `N123HQ`, or
FlightAware `fa_flight_id`), optional `provider`.

- **FlightAware**: `GET https://aeroapi.flightaware.com/aeroapi/flights/{ident}` with
  `x-apikey`. AeroAPI returns a list (up to ~14 days); the plugin picks an in-progress
  flight (`En Route`/`In Flight`/`Departed`) or otherwise the flight scheduled nearest to
  now. Returns `count` (candidates) and the selected normalized flight at top level.
- **Aviationstack**: `GET https://api.aviationstack.com/v1/flights` with `access_key`,
  `flight_iata` (or `flight_icao` when the ident has three leading letters + digits) and
  `limit=5`.

Normalized fields: `ident`, `ident_icao`, `ident_iata`, `airline`, `flight_number`,
`registration`, `origin`, `origin_icao`, `origin_iata`, `origin_name`, `destination`,
`destination_icao`, `destination_iata`, `destination_name`, `status`,
`scheduled_departure`, `scheduled_arrival`, `estimated_departure`, `estimated_arrival`,
`actual_departure`, `actual_arrival`, `gate` (origin gate, else destination gate),
`gate_origin`, `gate_destination`, `terminal`, `terminal_origin`, `terminal_destination`,
`delay_minutes` (departure delay in minutes, else arrival delay; negative means early),
`departure_delay_minutes`, `arrival_delay_minutes`, `cancelled`, `diverted`,
`fa_flight_id` (FlightAware), `aircraft_type`, `provider`.

### `flight_board`

Parameters: `airport` (IATA or ICAO), `direction` (`arrivals` or `departures`), `limit`
(1–50, default 20), optional `provider`.

- **FlightAware**: `GET https://aeroapi.flightaware.com/aeroapi/airports/{id}/flights`
  with `start` = now − 6 h, `end` = now + 18 h, `max_pages=1`. For arrivals the plugin
  merges `arrivals` (recently arrived) and `scheduled_arrivals` (expected) arrays; for
  departures it merges `departures` and `scheduled_departures`. Rows are de-duplicated by
  `fa_flight_id` and sorted by actual/estimated/scheduled time. **Important**: AeroAPI's
  `type` query parameter is `General_Aviation|Airline`, not a direction, so it is not
  sent (the direction-specific arrays come from the `/flights` response; separate
  `/flights/arrivals`, `/flights/departures`, `/flights/scheduled_*` endpoints also exist).
- **Aviationstack**: `/v1/flights` with `arr_iata`/`arr_icao` or `dep_iata`/`dep_icao`
  and `limit`. Returns live rows only, labeled `board_section: "live"`.

Returns `{ok, provider, airport, direction, limit, count, matched, window, flights}`
(`window` is null for Aviationstack). Each row has the normalized flight fields plus
`board_section` (`arrived`, `departed`, `scheduled`, or `live`).

### `flight_airport_delays`

Parameter: `airport`, optional `provider` (FlightAware only). Queries
`GET https://aeroapi.flightaware.com/aeroapi/airports/{id}/delays` with `x-apikey`.
Returns `{ok, provider, airport, category, color, delay_seconds, delay_minutes, reasons,
note}` where each reason has `category`, `color`, `delay_seconds`, `delay_minutes`,
`reason`. These are **airport-level** delay reasons; individual flights can be delayed
without an airport-level delay being reported.

## CLI

```
eva flight status [--json]
eva flight lookup <ident> [--provider flightaware|aviationstack] [--json]
eva flight board <airport> --direction arrivals|departures [--limit N]
                  [--provider flightaware|aviationstack] [--json]
eva flight delays <airport> [--json]
```

## API notes and verification

- **FlightAware AeroAPI**: base URL, `x-apikey` authentication, `/flights/{ident}`,
  `/airports/{id}/flights` (response arrays and `start`/`end` parameters),
  `/airports/{id}/delays`, and the `type` enum were verified against FlightAware's
  published AeroAPI OpenAPI specification (downloaded schema, `servers:
  https://{env}.flightaware.com/aeroapi`, `ApiKeyAuth` in header `x-apikey`). Live
  no-key probes of `/flights/AC101` and `/airports/KJFK/delays` returned HTTP 401
  `{"title": "Invalid API key", "reason": "INVALID_API_KEY", ...}`, confirming
  host/path/TLS and the error shape. Successful queries were **not** tested because no
  AeroAPI key is available in this environment.
- **Aviationstack**: base `https://api.aviationstack.com/v1`, `access_key` query
  authentication, `/flights` filters `flight_iata`/`flight_icao` and
  `arr_iata`/`arr_icao`/`dep_iata`/`dep_icao`, and the `{pagination, data}` envelope
  match the current APILayer/Aviationstack documentation. Current docs (2026) state
  HTTPS is available on all plans, so this plugin uses HTTPS only; older free-tier keys
  historically returned `https_access_restricted` (error 105) and may need a paid plan.
  A live no-key probe returned HTTP 401 `invalid_access_key`, confirming host/path/TLS.
  Successful queries were **not** tested. The free plan is limited to real-time flights
  and roughly 100 requests/month, and has no airport-delay endpoint.
- **Security/limits**: stdlib `urllib` only; fixed HTTPS bases; timeouts; ids/airport
  codes validated and URL-quoted; parameters built with `urlencode`; response bodies
  capped at 4 MiB; keys redacted from error messages and URLs kept out of errors; no
  telemetry, subprocesses, background work or cache. Each call fetches live and may incur
  provider charges (AeroAPI is billed per result set).

## Privacy and terms

Flight queries send only the ident/airport and time window you request to FlightAware
and/or Aviationstack. Both services' terms and privacy policies apply; check plan limits
and commercial-use restrictions (Aviationstack's free plan is non-commercial). Flight
data can be delayed, incomplete or wrong — this plugin is informational only and must
not be used for operational, navigation, emergency or safety decisions. Plugin code is
MIT licensed.

## Tests

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/flight-desk/tests -q
```

Tests are offline: injected fake fetchers cover provider request/response paths and
fallback behavior, and monkeypatched `urllib.request.urlopen` exercises the production
transport.
