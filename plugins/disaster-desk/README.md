# disaster-desk

Eva plugin `disaster-desk` — US, Caribbean and global disaster board: FEMA declarations,
GDACS alerts, ReliefWeb humanitarian items and FEMA National Shelter System lookups.
Toolset: `disaster-desk`.

Official emergency instructions and evacuation orders always prevail over this data, and
public feeds may lag. Verify with the responsible agency before acting.

## Install

```bash
eva plugins install disaster-desk --enable
```

ReliefWeb's tool is the only one that needs a credential-like setting: a **pre-approved
`appname`** (see below). The other sources are keyless.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `disaster_status` | none | `{ok, plugin, version, verified_at, checked_at, sources, settings, disclaimers}`. No network. Source statuses, layers and limits. |
| `disaster_declarations` | `state?` 2-letter code, `incident_type?`, `since_days` 1–90 (default 30), `limit` 1–25 (default 15) | `{ok, fetched_at, source, filters, count, retrieved, rows_scanned, pages, declarations, note}`. Each declaration: `{id, disaster_number, title, state, type, incident_type, declaration_date, start, end, url, designated_areas, designated_area_count}`. |
| `disaster_alerts` | `type?` (`EQ`/`TC`/`FL`/`VO`/`DR`/`WF` or all), `min_alert?` (`Green`/`Orange`/`Red`, default `Orange`), `days` 1–90 (default 30), `limit` 1–25 (default 15) | `{ok, fetched_at, source, filters, count, retrieved, alerts, note}`. Each alert: `{id, type, episode_id, title, alert_level, severity, country, lat, lon, from_date, to_date, url, source:'GDACS'}`. |
| `disaster_reports` | `query?`, `country?` (ISO3 code or name), `limit` 1–20 (default 15) | `{ok, fetched_at, source, query, country, count, retrieved, reports, note}`. Each item: `{id, title, country, status, date, url, source:'ReliefWeb'}`. Requires `reliefweb_appname`; without it returns `ToolError` `appname_required`. |
| `disaster_shelters` | `state?` 2-letter code, `lat?`+`lon?`+`radius_km?` (1–500 km together), `open_only?` (default true), `limit` 1–25 (default 15) | `{ok, fetched_at, source, open_only, layer, layer_name, filters, count, retrieved, truncated, shelters, note}`. Each shelter: `{name, address, city, state, zip, lat, lon, status, phone, capacity, source:'FEMA NSS'}`. |

Tool errors are returned as `ToolError` values (`reason` details include `invalid_state`,
`invalid_type`, `invalid_alert_level`, `invalid_location`, `appname_required`,
`appname_rejected`, `http`, `network`, `too_large`, `bad_upstream_response`,
`upstream_error`); handlers never raise.

## CLI

```bash
eva disaster status [--json]
eva disaster declarations [--state XX] [--incident-type TYPE] [--since-days N] [--limit N] [--json]
eva disaster alerts [--type EQ|TC|FL|VO|DR|WF|all] [--min-alert Green|Orange|Red] [--days N] [--limit N] [--json]
eva disaster reports [--query TEXT] [--country CODE|NAME] [--limit N] [--json]
eva disaster shelters [--state XX] [--lat LAT --lon LON --radius-km KM] [--include-closed] [--limit N] [--json]
```

CLI errors print `✗ …` and exit 1. `--include-closed` maps to `open_only=false`
(layer 5, mostly closed facilities). `reports` fails with `✗ …` until an approved
`reliefweb_appname` is configured.

## Source coverage (live-checked 2027-01-02)

| Source | Status | Details / caveats |
|---|---|---|
| **OpenFEMA API v2** `DisasterDeclarationsSummaries` | verified | `https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries` — OData `$filter` (declarationDate window, `state eq`, `substringof(...,incidentType)`), `$orderby=declarationDate desc`, `$top`/`$skip` paging. Newest row at check: `FM-5680-HI`, declarationDate 2026-12-29. OpenFEMA lists one row per designated area; rows are deduplicated by `femaDeclarationString`/`disasterNumber` (first 10 areas listed, count included). Covers US states, DC and territories only. |
| **GDACS** `geteventlist/SEARCH` | verified | `https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH` — params `fromDate`, `toDate`, `eventlist` (comma list), `alertlevel` (semicolon list), `limit`. 6 Orange/Red events matched 2026-12-01..2027-01-02 at check. **The endpoint ignored `limit`** and returned up to 100 features, so results are capped locally and sorted by alert level (Red, Orange, Green) then newest `from_date`. Alert levels are model-derived global estimates. |
| **ReliefWeb API v2** `/v2/disasters` | requires appname | v1 was decommissioned (**HTTP 410** at check); v2 requires a pre-approved `appname` and returned **HTTP 403 AccessDeniedHttpException** for `appname=eva` and other unapproved values. Request one via https://apidoc.reliefweb.int/#appname and configure `reliefweb_appname`; otherwise `disaster_reports` refuses with `appname_required`. Uses `profile=list`, `preset=latest`, optional `query[value]`, and `filter[field]`/`filter[value]` (`primary_country.iso3` for 3-letter codes, else `country.name`). |
| **FEMA National Shelter System** FeatureServer | verified | `https://gis.fema.gov/arcgis/rest/services/NSS/FEMA_NSS/FeatureServer` — at check: layer 0 **Open Shelters = 0**, layer 1 Closed Shelters = 72,035, layer 2 Full = 0, layer 3 Alert = 0, layer 5 **Shelter Locations = 71,938**; `shelter_status_code` OPEN 0 / CLOSED 71,938. Layer 0 empty outside activations is normal; `open_only=false` queries layer 5 (a planning registry of mostly closed facilities). `status` prefers `shelter_status_code` over the legacy `status` field (16 legacy `status='OPEN'` rows disagreed at check). Radius search uses ArcGIS geometry point + `distance` in km (verified with a 50 km query near Nashville, TN). |

ReliefWeb responses could not be live-verified end to end because of the appname gate; URL
construction follows the v2 documentation (GET `query[value]`, `filter[field]/filter[value]`,
`profile=list`, `preset=latest`). Treat `disaster_reports` as implemented-but-gated.

## Data sources and disclosure

- Read-only HTTPS GET requests with a configurable timeout (`request_timeout_seconds`).
- Fixed hosts only: `www.fema.gov`, `www.gdacs.org`, `api.reliefweb.int`, `gis.fema.gov`.
- Tool arguments never contain URLs; no SSRF surface.
- No files, database, cache, telemetry or subprocesses.
- Declarations, alerts, ReliefWeb items and shelter statuses are informational; official
  emergency instructions and evacuation orders always prevail.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout (1–120 s). |
| `reliefweb_appname` | `""` | Pre-approved ReliefWeb API v2 appname. Empty disables `disaster_reports` with an honest error. |

Set with `eva config set --force plugins.entries.disaster-desk.settings.reliefweb_appname <APPNAME>`.

## Tests

Run from the Eva checkout (offline; injectable fetcher + monkeypatched `urlopen`):

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/disaster-desk/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `datetime`) — works on NetBSD, FreeBSD,
Linux and macOS with no extra dependencies. No `platforms:` restriction is declared.
