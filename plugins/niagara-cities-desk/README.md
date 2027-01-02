# Niagara Cities Desk

Eva plugin `niagara-cities-desk` (toolset `niagara-cities`) — a read-only reader for
the 12 Niagara municipalities reachable from the Welland/Niagara area: Welland,
St. Catharines, Niagara Falls, Thorold, Port Colborne, Fort Erie,
Niagara-on-the-Lake, Grimsby, Lincoln, Pelham, Wainfleet and West Lincoln.
See `plugin.yaml` for the manifest.

## Sources (live-verified 2027-01-02)

| Data | Source |
|---|---|
| City sites | Each municipality's own domain: `www.welland.ca`, `www.stcatharines.ca`, `niagarafalls.ca`, `www.thorold.ca`, `www.portcolborne.ca`, `www.forterie.ca`, `notl.org`, `www.grimsby.ca`, `www.lincoln.ca`, `www.pelham.ca`, `www.wainfleet.ca`, `www.westlincoln.ca` (plus `www.` variants where the bare host is listed). |
| Contact (`city_info`) | The city's configured contact page (`/contact-us/`, `/council-and-administration/contact-us/`, `/city-government/contact-us/`, `/council-administration/contact-us/`, `/government-news/contact-us`, `/contact/`, `/Contact`, `/contacts-directory/`, `/contact` …), homepage/footer extraction as fallback when the contact page is unavailable or publishes no phone/address. Address/phone/fax/email/hours are parsed live; unknown fields are `null`, never guessed. |
| News (`city_news`, `cities_digest`) | Each city's news listing parsed live (linked headings, article cards, news anchors; stdlib `html.parser`), or its RSS/Atom feed when the listing URL serves or links one. Verified listings include Welland `/news/`, St. Catharines `/news/`, Niagara Falls `/news/`, Thorold `/news`, Port Colborne `/government-news/news-notices`, Fort Erie `/news`, Grimsby `/news/`, Lincoln `/council-administration/news-updates`, Pelham `/news/`, Wainfleet `/news`, West Lincoln `/news/`. Dates are reported only when the listing shows them (`<time datetime>` or explicit date text). |
| Open data (`city_opendata`, `city_permits`) | Niagara Open Data CKAN `https://niagaraopendata.ca/api/3/action/package_search` filtered per municipality: `city-of-welland`, `city-of-st-catharines` (incl. nightly **Building Permits** and **Ontario 511 Events** datasets), `city-of-niagara-falls`, `town-of-fort-erie`, `town-of-lincoln`, `niagara-on-the-lake`. The other six municipalities have no CKAN organization as of 2027-01-02 and report that explicitly. |
| ArcGIS Hub (`city_opendata`) | OGC records search `/api/search/v1/collections/all/items` for the three hub cities: Welland `open-welland.hub.arcgis.com`, St. Catharines `st-catharines-open-data-2-stcatharines.hub.arcgis.com`, Niagara Falls `open.niagarafalls.ca`. Hub item URLs are returned as links only, never fetched. |
| Welland facilities (`city_recreation`) | Bounded FeatureServer queries (`where=1=1`, `resultRecordCount` capped) on `arcgisweb.welland.ca/serverprod/rest/services/OpenData/OPENDATA_Active_Municipal_Facilities` and `OPENDATA_Parks`. Welland's `OPENDATA_Building_Permits_Pre_May_2019` layer is linked from `city_permits`. |
| Recreation portals (`city_recreation`) | Account-based portals are **deep links only — never logged into or booked through**: Welland “Active in Welland”, St. Catharines ActiveSTC, Niagara Falls ActiveNet and Thorold RecDesk (all `anc.ca.apm.activecommunities.com/*` Active Communities style), extracted live from each city's recreation landing page when possible, else the configured public portal URL. Port Colborne uses leisure-guide-style registration on its city recreation pages. |
| Permits / service requests (`city_permits`) | Deep links to each city's CityView/CloudPermit-style permit pages. St. Catharines’ Service Request Portal (`/news-notices-and-updates/service-request-portal/`, lookup by request number + last name) is a deep link only — that lookup is never performed by this plugin. |

Known live caveat (2027-01-02): `notl.org` resolves but `www.notl.org` has no address
record in this environment and the bare host’s TLS certificate does not match
`notl.org`, so Niagara-on-the-Lake pages currently fail fetch with a labelled error
while its CKAN organization (`niagara-on-the-lake`) still works through
`city_opendata`. The plugin tolerates this per city (status/digest label it).

## Tools (toolset `niagara-cities`)

- `cities_status` — per-city reachability matrix: homepage fetch per city
  (title, phone found) + CKAN `rows=1` dataset counts for configured orgs +
  summary counts. Unreachable cities are `reachable=false` with a labelled
  `error` instead of raising.
- `city_info(city)` — `address, phone, fax, email, hours, page_title` parsed
  live from the contact page (homepage fallback), `source_url(s)`, cache
  meta. Unknown fields are `null`.
- `city_news(city, limit=5)` — `title, url, date, date_label, excerpt` items
  in listing order (usually newest first); `limit` 1–25.
- `city_recreation(city, limit=10)` — `registration_landing_url`,
  `registration_portal_url`, `account_required`, `account_note`,
  `facility_highlights[]` (Welland ArcGIS only; empty elsewhere, never
  invented) and labelled `errors`/`partial`.
- `city_permits(city)` — `permit_search_url` (deep link only),
  `service_request_portal_url` (St. Catharines only, else `null`),
  `ckan_org`, and open permit `datasets[]` (CKAN `organization:… permits`
  filtered to permit-named datasets; Welland also links its ArcGIS
  pre-2019 permits layer).
- `city_opendata(city, query="", limit=10)` — `ckan{organization, count,
  search_url, datasets[]}` (`title, name, url, notes_excerpt,
  num_resources, metadata_modified, resources[]`) plus
  `arcgis_hub{base_url, count, items[]}` for the three hub cities.
- `cities_digest(limit_per_city=3)` — combined latest news across all 12
  cities: per-city sections with `ok/error`, `total_items`, `partial`.
  If every city fails, the tool returns a `ToolError`.

City arguments accept the canonical slugs (`welland`, `st-catharines`,
`niagara-falls`, `thorold`, `port-colborne`, `fort-erie`,
`niagara-on-the-lake`, `grimsby`, `lincoln`, `pelham`, `wainfleet`,
`west-lincoln`) with forgiving aliases (`St. Catharines`, `NOTL`,
`city of welland`, `westlincoln.ca`, …). Unknown cities return a clean
`unknown_city` error listing the supported slugs.

CLI: `eva niagara-cities status|info|news|recreation|permits|opendata|digest`
with `--json` on **every** subcommand. `info|news|recreation|permits|opendata`
take a `<city>` positional (aliases accepted); `news`/`recreation` take
`--limit`, `opendata` takes `--query`/`--limit`, `digest` takes
`--limit-per-city`.

## Settings, caching and errors

- `cache_ttl_seconds` (int, default 300; 0 disables): parsed readings are
  cached in profile plugin state. A failed refresh with an expired cache
  serves the last reading labelled `stale=true` with `cache_error`.
- `request_timeout_seconds` (int, default 20, range 1–120).
- Failures return clean `ToolError` reasons (`network`, `http`, `not_found`,
  `rate_limited`, `refused`, `too_large`, `bad_upstream_response`,
  `unknown_city`, `invalid_limit`, `invalid_query`, …). Missing data is
  reported as an empty list / `null` with a note — contacts, news items and
  datasets are never invented.

## Privacy and disclosure

- **No personal data is hardcoded anywhere** (code, tests or docs beyond the
  synthetic `example.org` fixtures): city-hall contacts are parsed live from
  municipal pages at fetch time, and only public organizational information
  (addresses, general phones/emails as published) is returned.
- Read-only HTTPS GETs to the 12 city hosts (with `www.` variants) and the
  shared open-data hosts (`niagaraopendata.ca`, `open-welland.hub.arcgis.com`,
  `open.niagarafalls.ca`, `st-catharines-open-data-2-stcatharines.hub.arcgis.com`,
  `arcgisweb.welland.ca`) only — `allowed_hosts` is enforced before every
  request, with a guarded redirect handler on the stdlib fallback. Tool
  arguments never carry URLs. No API keys, accounts, credentials, telemetry,
  subprocesses or background polling.
- The plugin **never logs in, books recreation programs, submits permit or
  service-request forms, or performs service-request lookups**: those portals
  are deep links only.

## Tests

Offline fixture tests (synthetic city pages, RSS, CKAN/Hub/ArcGIS JSON;
invented `example.org` contacts, no network):

```
cd /srv/eva-market/plugins/niagara-cities-desk && HERMES_HOME=/srv/eva-home/cache/scratch/skillcheck/home PYTHONPATH=/srv/eva-agent uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 pytest -q tests
```
