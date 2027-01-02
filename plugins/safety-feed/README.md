# safety-feed

Eva plugin `safety-feed` — public-safety incident feeds from verified open city data.
See `plugin.yaml` for the manifest.

## Sources (live-verified 2027-01-02)

| City key | Dataset | Endpoint |
| --- | --- | --- |
| `seattle` | Seattle Real Time Fire 911 Calls (Seattle Fire Department), `kzjm-xkqj` | `https://data.seattle.gov/resource/kzjm-xkqj.json` |
| `sf` | Police Department Incident Reports: 2018 to Present (SFPD), `wg3w-h783` | `https://data.sfgov.org/resource/wg3w-h783.json` (redirects to `data.sf.gov`) |

Only these two feeds are supported. `seattle` covers fire/EMS 911 dispatches, not
police; `sf` covers police incident reports, not fire/EMS or live CAD. Both publish
naive local Pacific wall-clock timestamps (no UTC offset). Seattle updates about every
5 minutes; SFPD publishes daily and lagged by a day or more when checked (newest
incident `2026-12-31T23:35` local, `data_as_of` `2027-01-01T09:36:45` local, while
queried on 2027-01-02) — SFPD maps incident locations to nearby intersections for
anonymity, and several offense rows may share one `incident_number`.

## Tools (toolset `safety-feed`)

- `safety_status` — verified feeds, coverage, update/lag notes, limits, ethics. No network.
- `safety_sources` — supported datasets, endpoints, portals, field mappings. No network.
- `safety_incidents` — `city` (`seattle`|`sf`, aliases accepted), `since_hours` 1–48
  (default 6), optional `type` case-insensitive substring filter on the normalized
  type/category, `limit` 1–25 (default 20).

Incidents are normalized to `{city, id, type, address, datetime, lat, lon, status,
source, source_url}` with missing values `null`. The look-back window is computed in
UTC and converted to Pacific wall-clock time for the SoQL `$where` filter; results are
ordered newest first and deduplicated by incident id. When the window is empty, one
follow-up one-row query reports the newest matching item in the feed so lag is not
mistaken for calm. Upstream/network errors become `ToolError`s; coordinates that the
feed does not publish are `null` (never invented).

CLI: `eva safety status | sources | incidents` (all support `--json`; CLI errors print
`✗ …` and exit 1). `incidents` takes `--city`, `--since-hours`, `--type`, `--limit`.

## Ethics and disclosure

Public open data only: **no private scanner audio, no credentials, no personal
identification, no PII amplification**. Do not use for surveillance, profiling or
identifying individuals. Feeds are delayed, redacted and may be revised. **Not live
emergency dispatch and not for emergencies — call 911.** Informational only.

Read-only HTTPS GET requests with stdlib `urllib`, timeout, `urlencode` and a
descriptive User-Agent to the two fixed Socrata endpoints; tool arguments never carry
URLs. No API keys, cache, database, telemetry, subprocesses or background polling.

## Tests

From the Eva checkout:

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/safety-feed/tests -q
```
