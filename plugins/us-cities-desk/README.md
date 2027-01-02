# US Cities Desk

Eva plugin `us-cities-desk` (toolset `us-cities`) — a read-only reader for
30 US cities: New York, Los Angeles, Chicago, Houston, Phoenix, Philadelphia,
San Antonio, San Diego, Dallas, Austin, San Francisco, Seattle, Denver,
Washington DC, Boston, Atlanta, Miami, Minneapolis, Detroit, Portland,
Las Vegas, Nashville, Baltimore, Milwaukee, Albuquerque, Charlotte, Columbus,
Indianapolis, San Jose and Jacksonville.
See `plugin.yaml` for the manifest.

## Sources (live-verified 2027-01-02)

| Data | Source |
|---|---|
| City sites | Each city's own domain: `www.nyc.gov`, `lacity.gov`, `www.chicago.gov`, `www.houstontx.gov`, `www.phoenix.gov`, `www.phila.gov`, `www.sa.gov`, `www.sandiego.gov`, `www.dallascityhall.com`, `www.austintexas.gov`, `www.sf.gov`, `www.seattle.gov`, `www.denvergov.org`, `dc.gov`, `www.boston.gov`, `www.atlantaga.gov`, `www.miami.gov`, `www.minneapolismn.gov`, `detroitmi.gov`, `www.portland.gov`, `www.lasvegasnevada.gov`, `www.nashville.gov`, `www.baltimorecity.gov`, `city.milwaukee.gov`, `www.cabq.gov`, `www.charlottenc.gov`, `www.columbus.gov`, `www.indy.gov`, `www.sanjoseca.gov`, `www.coj.net` (plus `www.` variants). |
| Contact (`city_info`) | The city's configured contact page where one verified (NYC `/home/contact-us.page`, LA `/contact`, Austin `/contact`, Boston via homepage, …), homepage/footer extraction as fallback. Address/phone/fax/email/hours are parsed live; unknown fields are `null`, never guessed. |
| News (`city_news`, `us_digest`) | Each city's news listing parsed live (linked headings, article cards, news anchors; stdlib `html.parser`), or its RSS/Atom feed when the listing URL serves or links one. Dates are reported only when the listing shows them. |
| Socrata (`city_opendata`, `city_permits`) | Uniform catalog search `https://api.us.socrata.com/api/catalog/v1?domains=<domain>` for New York (`data.cityofnewyork.us`, ~3047 datasets on probe), Los Angeles (`data.lacity.org`, ~927), Chicago (`data.cityofchicago.org`), Austin (catalog `datahub.austintexas.gov` ~2203 / resource `data.austintexas.gov`), San Francisco (`data.sfgov.org`), Seattle (catalog `cos-data.seattle.gov` / resource `data.seattle.gov`), Dallas (`www.dallasopendata.com` ~1087) and Miami (`data.miamigov.com`). Verified permit datasets with bounded SODA records: Chicago **ydr8-5enu**, Austin **3syk-w9eu**, Seattle **76t5-zqzr** (no date field on probe, so no `$order`). An optional `socrata_app_token` setting is sent as `X-App-Token` and never echoed. |
| CKAN (`city_opendata`, `city_permits`, `city_311` fallback) | Boston `https://data.boston.gov/api/3/action/package_search` (incl. its 311 Service Requests dataset), Houston `data.houstontx.gov`, San Antonio `data.sanantonio.gov` (Building Permits dataset answers), Milwaukee `data.milwaukee.gov`, San Jose `data.sanjoseca.gov`. Verified live 2027-01-02. |
| ArcGIS Hub (`city_opendata`, `city_recreation`, `city_permits`) | OGC records search `/api/search/v1/collections/all/items` for 15 hub cities: Philadelphia `phl.opendata.arcgis.com`, Phoenix `phoenix.opendata.arcgis.com`, Denver `opendata-geospatialdenver.hub.arcgis.com` (347 matched), DC `opendata.dc.gov`, Minneapolis `opendata.minneapolismn.gov`, Detroit `detroitmi.opendata.arcgis.com` (1471), Portland `gis-pdx.opendata.arcgis.com` (369), Las Vegas `opendataportal-lasvegas.opendata.arcgis.com`, Nashville `data.nashville.gov`, Baltimore `data.baltimorecity.gov`, Charlotte `data.charlottenc.gov`, Columbus `opendata.columbus.gov`, Indianapolis `data.indy.gov`, Atlanta `dpcd-coaplangis.opendata.arcgis.com` (City Planning hub, 59) and San Diego `sandiego.opendata.arcgis.com` (563; `data.sandiego.gov` is a custom catalog frontend, so the Hub org is searched). Hub item URLs are returned as links only, never fetched. |
| No verified API | Albuquerque (ABQ Data directory page at `www.cabq.gov/abq-data/`, no search API) and Jacksonville (ArcGIS REST services via `maps.coj.net`, no public catalog search verified; `www.coj.net` was also unreachable from the probe environment). These degrade honestly to parsed contact/news plus a landing deep link and an explicit empty dataset list — never invented datasets. |
| 311 (`city_311`) | **Read-only lookup** by `service_request_id` or bounded address/service text; never submits, never cached. San Francisco Open311 `https://mobile311.sfgov.org/open311/v2/requests.json` answered keyless on probe, with Socrata **311 Cases vw6y-z8j6** fallback. Chicago Open311 `http://311api.cityofchicago.org/open311/v2` (documented key-on-request; answered a recent-window read keyless on probe) — the plugin's single http exception, read-only GETs only, and the configured key is never sent over http — with Socrata **v6vf-nfxy** fallback. Boston Open311 `https://311.boston.gov/open311/v2` (key-on-request; answered keyless on probe) with a CKAN 311 dataset-search fallback. New York via Socrata **erm2-nwe9**. The optional `open311_api_key` setting is sent only as an `api_key` parameter on https bases and never echoed. All other cities return a labelled `unavailable` mode (or `key_required` when Open311 exists but every path failed) with a deep link. |
| Recreation portals (`city_recreation`) | Account-based portals are **deep links only — never logged into or booked through**: portal links (ActiveNet/Active Communities, PerfectMind/Xplor, RecTrac/WebTrac style) are extracted live from each city's recreation landing page when present. Facility highlights come from a bounded portal search (`q=facility`, filtered to facility-named items) for searchable-portal cities; empty elsewhere. |
| Permits (`city_permits`) | Deep links to each city's permit pages (searching/applying happens on the city site; deeper NYC/Chicago permit search remains in `permits-desk` — not duplicated here). Live permit records: bounded SODA queries for Chicago/Austin/Seattle (newest first where a date field exists; with `--query`, an address-contains `$where`). Permit-named catalog/CKAN/Hub datasets everywhere else a portal verifies. |

Known live caveats (2027-01-02): several city sites returned bot-wall or
challenge responses from the verification environment (Phoenix, San Antonio,
Denver, DC, Atlanta, Miami, Charlotte, Columbus, San Jose `HTTP 403`;
SF.gov `HTTP 202`), so their contact/news tools label that error while their
open-data APIs answer normally. Miami's Socrata resource host
(`data.miamigov.com`) intermittently failed DNS during probing while its
catalog search answered. Chicago Open311's HTTPS certificate does not match
`311api.cityofchicago.org`, hence the single documented http exception above.
The plugin tolerates all of these per city (status/digest label them).

## Tools (toolset `us-cities`)

- `us_status` — per-city reachability + portal-type matrix: homepage fetch
  per city (title, phone found), `portal_type`/`portal_label`/`311_mode` per
  city, CKAN `rows=1` / Socrata `limit=1` dataset counts, and summary counts
  by portal type. Unreachable cities are `reachable=false` with a labelled
  `error` instead of raising.
- `city_info(city)` — `address, phone, fax, email, hours, page_title` parsed
  live from the contact page (homepage fallback), `source_url(s)`, cache
  meta. Unknown fields are `null`.
- `city_news(city, limit=5)` — `title, url, date, date_label, excerpt` items
  in listing order (usually newest first); `limit` 1–25.
- `city_recreation(city, limit=10)` — `registration_landing_url`,
  `registration_portal_url`, `account_required`, `account_note`,
  `facility_highlights[]` (searchable-portal cities only; empty elsewhere,
  never invented) and labelled `errors`/`partial`.
- `city_permits(city, query="")` — `permit_search_url` (deep link only),
  `portal_type`, `ckan_org` (CKAN cities), `socrata_dataset` +
  `permits_api_url` + bounded `permit_records[]` (Chicago/Austin/Seattle;
  `query` is an address-contains filter), and open permit `datasets[]`
  filtered to permit-named items elsewhere.
- `city_opendata(city, query="", limit=10)` — unified normalized
  `datasets[]` (`title, name, organization, url, updated, notes_excerpt,
  formats, resources[], source`) from the city's Socrata catalog / CKAN /
  ArcGIS Hub portal, plus per-source sections (`ckan`, `arcgis_hub`,
  `socrata`) and `portal{type, label, configured, landing_url, search_url}`.
  No-API cities return an explicit empty list.
- `city_311(city, service_request_id="", query="")` — read-only lookup:
  `mode` (`open311`/`socrata_dataset`/`ckan_dataset_search`/`key_required`/
  `unavailable`), bounded `requests[]`, CKAN-fallback `datasets[]`, and
  `deep_link_311_url`. Provide exactly one of id/query. Never submits.
- `us_digest(limit_per_city=3)` — combined latest news across all 30
  cities: per-city sections with `ok/error`, `total_items`, `partial`.
  If every city fails, the tool returns a `ToolError`.

City arguments accept the canonical slugs (`new-york`, `los-angeles`,
`chicago`, `houston`, `phoenix`, `philadelphia`, `san-antonio`, `san-diego`,
`dallas`, `austin`, `san-francisco`, `seattle`, `denver`, `washington-dc`,
`boston`, `atlanta`, `miami`, `minneapolis`, `detroit`, `portland`,
`las-vegas`, `nashville`, `baltimore`, `milwaukee`, `albuquerque`,
`charlotte`, `columbus`, `indianapolis`, `san-jose`, `jacksonville`) with
forgiving aliases (`NYC`, `New York City`, `Philly`, `DC`, `PDX`, `ABQ`,
`city of chicago`, `chicago.gov`, …; accents and punctuation are normalized).
Unknown cities return a clean `unknown_city` error listing the supported slugs.

CLI: `eva us-cities status|info|news|recreation|permits|opendata|three11|digest` — the subcommand is spelled `three11` because the SDK rejects all-numeric CLI words (`311` is not an identifier) and the validator forbids private-state workarounds; the tool remains `city_311`
with `--json` on **every** subcommand. `info|news|recreation|permits|opendata|311`
take a `<city>` positional (aliases accepted); `news`/`recreation` take
`--limit`, `permits` takes `--query`, `opendata` takes `--query`/`--limit`,
`three11` (311 lookup) takes `--id` or `--query`, `digest` takes `--limit-per-city`.

## Settings, caching and errors

- `cache_ttl_seconds` (int, default 300; 0 disables): parsed readings are
  cached in profile plugin state. A failed refresh with an expired cache
  serves the last reading labelled `stale=true` with `cache_error`.
  `city_311` lookups bypass the cache (fresh by-id reads).
- `request_timeout_seconds` (int, default 20, range 1–120).
- `socrata_app_token` (str, optional): sent only as the `X-App-Token` header
  for Socrata catalog/SODA requests; never echoed in output, logs, or URLs
  (`us_status` reports only `socrata_app_token_configured`).
- `open311_api_key` (str, optional): sent only as the `api_key` query
  parameter on https Open311 bases when configured; never sent over
  Chicago's http endpoint and never echoed (`us_status` reports only
  `open311_api_key_configured`).
- Failures return clean `ToolError` reasons (`network`, `http`, `not_found`,
  `rate_limited`, `refused`, `too_large`, `bad_upstream_response`,
  `unknown_city`, `invalid_limit`, `invalid_query`, …). Missing data is
  reported as an empty list / `null` with a note — contacts, news items,
  datasets and 311 requests are never invented.

## Privacy and disclosure

- **No personal data is hardcoded anywhere** (code, tests or docs beyond the
  synthetic `example.org` fixtures): city-hall contacts are parsed live from
  municipal pages at fetch time, and only public organizational information
  (addresses, general phones/emails as published) is returned.
- Read-only HTTPS GETs to the 30 city hosts (with `www.` variants) and the
  per-city open-data hosts (`api.us.socrata.com`, `data.cityofnewyork.us`,
  `data.lacity.org`, `data.cityofchicago.org`, `datahub.austintexas.gov`,
  `data.austintexas.gov`, `data.sfgov.org`, `cos-data.seattle.gov`,
  `data.seattle.gov`, `www.dallasopendata.com`, `data.miamigov.com`,
  `data.boston.gov`, `data.houstontx.gov`, `data.sanantonio.gov`,
  `data.milwaukee.gov`, `data.sanjoseca.gov`, `phl.opendata.arcgis.com`,
  `phoenix.opendata.arcgis.com`,
  `opendata-geospatialdenver.hub.arcgis.com`, `opendata.dc.gov`,
  `opendata.minneapolismn.gov`, `detroitmi.opendata.arcgis.com`,
  `gis-pdx.opendata.arcgis.com`,
  `opendataportal-lasvegas.opendata.arcgis.com`, `data.nashville.gov`,
  `data.baltimorecity.gov`, `data.charlottenc.gov`, `opendata.columbus.gov`,
  `data.indy.gov`, `dpcd-coaplangis.opendata.arcgis.com`,
  `sandiego.opendata.arcgis.com`, `data.detroitmi.gov`, `data.phoenix.gov`,
  `data.sandiego.gov`, `mobile311.sfgov.org`,
  `311api.cityofchicago.org` (http, read-only GETs only),
  `311.boston.gov`) only — `allowed_hosts` is enforced before every request,
  with a guarded redirect handler on the stdlib fallback. Tool arguments never
  carry URLs. No accounts, credentials (beyond the optional Socrata/Open311
  settings above), telemetry, subprocesses or background polling.
- The plugin **never logs in, books recreation programs, submits permit
  forms, or files 311 requests**: those portals are deep links / read-only
  lookups only.

## Tests

Offline fixture tests (synthetic city pages, RSS, Socrata catalog/CKAN/Hub/
Open311 JSON+HTML; invented `example.org` contacts, no network):

```
cd /srv/eva-market/plugins/us-cities-desk && HERMES_HOME=/srv/eva-home/cache/scratch/skillcheck/home PYTHONPATH=/srv/eva-agent uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 pytest -q tests
```
