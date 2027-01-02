# charge-map

Eva plugin `charge-map` — EV charging station lookup through the OpenChargeMap API v3
(`https://api.openchargemap.io/v3/poi/`). Three tools (toolset `charge-map`:
`charge_status`, `charge_nearby`, `charge_detail`) and `eva charge status|nearby|detail`.
Tests: `cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/charge-map/tests -q`.

## API key and fair use

**A free OpenChargeMap API key is required.** Verified live on 2027-01-02:

- `GET /v3/poi/?output=json&latitude=45.0&longitude=-75.0&...` with no key returned
  **HTTP 403** — `You must specify an API key using the key query parameter or x-api-key header.`
- The same request with an invalid key returned **HTTP 403** — `Invalid API key.`
- Older low-volume keyless examples no longer work from this host.

Register an application at <https://openchargemap.org/profile/applications> for a free key.
Set it in `plugins.entries.charge-map.settings.openchargemap_api_key` or export
`OPENCHARGEMAP_API_KEY` (the setting wins when both are present). The key is sent as the
`key` query parameter to `api.openchargemap.io` only and is never echoed in results, status
output or error messages.

OpenChargeMap's fair usage policy asks callers not to repeat duplicate queries, to
debounce/throttle requests and to host a mirror for high-volume use. This plugin has no
cache, no background polling and no telemetry; each tool call fetches live once, with a
custom User-Agent (`EvaChargeMap/0.1 ...`) and `client=eva-charge-map` so OCM can identify
the app.

## Tools

- `charge_status` — whether a key is configured and its source (`settings`, `env` or
  `none`), endpoint, settings, limits and notes. Never returns the key.
- `charge_nearby` — `latitude`, `longitude` (required, decimal degrees), `radius_km`
  (0.1–100, default 25), `connector` (optional OCM connection type code(s) such as `25` or
  `25,33`, or a name substring such as `Type 2`, `CCS`, `CHAdeMO`), `limit` (1–25, default
  25; also capped by `max_results`). Returns normalized stations:
  `{id, name, operator, operator_id, address, lat, lon, distance_km, connections: [{type,
  type_id, power_kw, voltage, amps, quantity}], usage_cost, status, status_id,
  last_verified, last_status_update, number_of_points, data_provider, data_provider_id,
  data_provider_license, source_url}` plus `count`, `returned_by_api`, `filtered_out`, `query`, `fetched_at`,
  `attribution` and `note`. An empty list is a normal result, not an error.
- `charge_detail` — `id` (positive OCM POI id). Returns `{station: {...}, fetched_at,
  attribution, note}` with reference data expanded (operator name, connection type names,
  status name) when OCM supplies it.

Numeric `connector` codes are sent server-side as `connectiontypeid`. Name filters request
non-compact records (`compact=false&verbose=true`) so `ConnectionType` names are present,
then filter client-side. Default nearby requests use OCM compact mode
(`compact=true&verbose=false`); in that mode OCM returns reference IDs instead of names, so
`operator` can be `null` (`operator_id` is still present) and connection `type` falls back
to `OCM connection type <id>`.

### Endpoint notes (verified 2027-01-02)

- Nearby: `GET https://api.openchargemap.io/v3/poi/?output=json&latitude=&longitude=&distance=&distanceunit=km&maxresults=&compact=true&verbose=false&client=eva-charge-map&key=`.
- Detail: `GET https://api.openchargemap.io/v3/poi/?output=json&chargepointid=<id>&compact=false&verbose=true&client=eva-charge-map&key=`.
  The current OpenAPI spec (v3.1, `openchargemap/ocm-docs`) documents `/poi` and
  `/referencedata` only; `/v3/poi/{id}` is **not** in that spec, so detail uses the
  documented `chargepointid` filter on `/poi`.
- Authenticated responses could not be live-probed without a key; field shapes are based
  on the published OpenAPI schema and matched defensively (both compact ID-only records and
  expanded reference objects are normalized). `DistanceUnit` 1 = miles (converted to km),
  2 = km. `StatusTypeID` 0 = Unknown and 50 = Operational are mapped when no status object
  is present; other IDs are reported via `status_id` with `status: null`.

## Data licence and attribution

- OpenChargeMap data is crowd-sourced. **User-contributed data is licensed CC BY 4.0**
  (not CC BY-SA); data imported from third-party Data Providers stays under each
  provider's licence, which is mixed and may include share-alike or non-commercial terms.
- OCM's terms require that the appropriate **Data Provider attribution (including licence
  terms) is visible to end users**. Every response includes an `attribution` note and each
  station carries its `source_url` (`https://openchargemap.org/site/poi/details/<id>`),
  where the Data Provider and licence are listed. In compact nearby results,
  `data_provider` is usually `null` and only `data_provider_id` is present; call
  `charge_detail` for the full record, or show the `source_url`.
- OCM offers an `opendata=true` API filter for strictly open-licensed records; this plugin
  does not expose it, so treat results as mixed-licence unless you check the provider.

## Availability gaps

OpenChargeMap is crowd-sourced and can be incomplete, stale or wrong. Status and
`last_verified` dates are only as fresh as contributor edits and check-ins; there is no
real-time occupancy, live pricing or reservation data. Always confirm live availability,
pricing, access and connector condition in the operator's app or website before relying on
a station — especially for trip planning or low-range situations. Never use this plugin as
the sole source for safety-critical or time-critical decisions.

## CLI

```
eva charge status [--json]
eva charge nearby --lat LAT --lon LON [--radius-km KM] [--connector FILTER] [--limit N] [--json]
eva charge detail --id ID [--json]
```

Errors exit 1 with `✗ …`; `--json` prints the same payloads the tools return. `charge` is
not used by any other plugin CLI root (checked statically against eva-market and the Eva
checkout).

## Settings

- `openchargemap_api_key` (str, default `""`) — free OCM API key; falls back to
  `OPENCHARGEMAP_API_KEY`.
- `request_timeout_seconds` (int, default 15, 1–120).
- `max_results` (int, default 25, 1–50) — default and cap for `charge_nearby` results
  (nearby is always capped at 25).

## Files

`plugin.yaml`, `__init__.py`, `store.py`, `tools.py`, `cli.py`, `tests/`. Production code
uses only the Python standard library (`urllib`, `json`, `os`, `re`, `math`, `time`);
no subprocesses, extra dependencies or telemetry.
