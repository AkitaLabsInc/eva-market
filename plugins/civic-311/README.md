# civic-311

Eva plugin `civic-311` — Open511 road events (DriveBC by default) and Open311 GeoReport
v2 city 311 services and service requests. See `plugin.yaml` for the manifest.

## Tools (toolset `civic-311`)

- `civic_status` — registry, endpoint verified flags, timeout and notes. No network.
- `civic_road_events` — active Open511 road events; `jurisdiction` (default `bc` =
  DriveBC `drivebc.ca`, `all` omits the filter, or another Open511 jurisdiction id),
  `bbox` (`min_lon,min_lat,max_lon,max_lat`) and `limit` (1–50, default 20).
- `civic_311_services` — Open311 `/services.json` for a city (`service_code`, `name`,
  `description`, optional group/type/metadata/keywords).
- `civic_311_requests` — Open311 `/requests.json?status=&service_code=&page=&page_size=`
  for a city; `status` defaults to `open` (`closed`/`all` allowed), `limit` 1–50.

CLI: `eva civic status | roads | services | requests` (all support `--json`; CLI errors
print `✗ …` and exit 1).

## Endpoint registry (live-checked 2027-01-02)

| City | Status | Endpoint / portal |
| --- | --- | --- |
| Boston | verified | `https://311.boston.gov/open311/v2` — services + requests HTTP 200 JSON, reads need no key |
| Chicago | verified | `http://311api.cityofchicago.org/open311/v2` — HTTP only; HTTPS certificate hostname mismatch |
| San Francisco | verified | `https://mobile311.sfgov.org/open311/v2` — omit `jurisdiction_id` (`sfgov.org` returns 404) |
| Montreal | link_only | https://donnees.montreal.ca/dataset/requete-311 — CKAN/CSV dataset, not Open311 |
| Vancouver | link_only | https://opendata.vancouver.ca/explore/dataset/3-1-1-service-requests/ — open data portal, not Open311 |
| Toronto | unavailable | wiki-listed `secure.toronto.ca/webwizard/ws` returned 404 on 2027-01-02 |
| Ottawa | unavailable | wiki-listed `city-of-ottawa-prod.apigee.net` host did not resolve on 2027-01-02 |
| Surrey | unavailable | discovery resolves but `/SR` and `/api/open311` paths returned 404 |

No Open511 endpoint other than DriveBC is built in. Road events depend on Open511;
cities without a confirmed Open311 endpoint return a `ToolError` (`link_only`,
`unavailable` or `no_endpoint`) — no URLs are invented.

## Settings

- `open511_base` — Open511 base URL (default `https://api.open511.gov.bc.ca`). Must be
  `https` with a public hostname and no query/fragment.
- `cities` — JSON object overriding/adding registry entries; keys are city slugs, `null`
  removes a built-in city. Entry fields: `label`, `country`, `status`
  (`verified|link_only|unavailable`), `base_url` (required for verified, must be https),
  `jurisdiction_id`, `portal_url`, `aliases`, `notes`, `verified_at`, `verification`.
- `request_timeout_seconds` — per-request timeout (default 15, range 1–120).

## Disclosure

Read-only GET requests with stdlib `urllib` and a timeout to the configured Open511 base
and the verified Open311 city host only; params built with `urlencode`. Tool arguments
never carry URLs. No API keys, credentials, files, cache, database, telemetry,
subprocesses or background polling. Public feeds may lag or be unavailable; results are
informational, not official advice. DriveBC data is under the Open Government Licence –
British Columbia.

## Tests

From the Eva checkout:

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/civic-311/tests -q
```
