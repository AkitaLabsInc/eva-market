# Canada Cities Desk

Eva plugin `canada-cities-desk` (toolset `canada-cities`) — a read-only reader for
19 Canadian cities: Toronto, Montreal, Mississauga, Calgary, Edmonton, Quebec City,
Yellowknife, Whitehorse, Brampton, Caledon, Milton, Regina, Vancouver, Victoria,
Kamloops, Halton Hills (Georgetown), London, Sarnia and Barrie.
See `plugin.yaml` for the manifest.

## Sources (live-verified 2027-01-02)

| Data | Source |
|---|---|
| City sites | Each city's own domain: `www.toronto.ca`, `montreal.ca`, `www.mississauga.ca`, `www.calgary.ca`, `www.edmonton.ca`, `www.ville.quebec.qc.ca`, `www.yellowknife.ca`, `www.whitehorse.ca`, `www.brampton.ca`, `caledon.ca`, `www.milton.ca`, `www.regina.ca`, `vancouver.ca`, `www.victoria.ca`, `www.kamloops.ca`, `www.haltonhills.ca`, `london.ca`, `www.sarnia.ca`, `www.barrie.ca` (plus `www.` variants). |
| Contact (`city_info`) | The city's configured contact page (Toronto `/contact-us/`, Montreal `/en/contact-us`, Calgary `/311.html`, Edmonton `/contactus`, Brampton `/EN/Online-Services/Contact-The-City`, …), homepage/footer extraction as fallback when the contact page is unavailable or publishes no phone/address (Quebec City and Halton Hills have no configured contact path and parse the homepage footer). Address/phone/fax/email/hours are parsed live; unknown fields are `null`, never guessed. |
| News (`city_news`, `canada_digest`) | Each city's news listing parsed live (linked headings, article cards, news anchors; stdlib `html.parser`), or its RSS/Atom feed when the listing URL serves or links one. Calgary news comes from `newsroom.calgary.ca`. Dates are reported only when the listing shows them (`<time datetime>` or explicit date text). |
| CKAN (`city_opendata`, `city_permits`) | Toronto `https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/package_search` (organization `city-of-toronto`; human portal `open.toronto.ca`), Montreal `https://donnees.montreal.ca/api/3/action/package_search` (`ville-de-montreal`), Regina `https://openregina.ca/api/3/action/package_search` (`city-of-regina`, incl. its **Building Permit Report** dataset). Verified live 2027-01-02 (Toronto permits search: 40 datasets; Regina: permit report is the top organization hit). |
| Socrata (`city_opendata`, `city_permits`) | Calgary `data.calgary.ca` and Edmonton `data.edmonton.ca` via the catalog API (`api.us.socrata.com/api/catalog/v1?domains=…`) for dataset search and bounded SODA records queries (`/resource/<id>.json?$limit&$order&$where`) over the verified permit datasets: Calgary **c2es-76ed** Building Permits (address field `originaladdress`), Edmonton **24uj-dj8v** General Building Permits (address field `address`; Edmonton's 311 dataset `q7ua-agfg` also answers). An optional `socrata_app_token` setting is sent as `X-App-Token` and never echoed. |
| Huwise ODS (`city_opendata`, `city_permits`) | Vancouver `https://opendata.vancouver.ca/api/explore/v2.1/catalog/datasets` (the old CKAN-style `/api/3/action` path 404s there; ODS v2.1 answers, incl. `issued-building-permits`). |
| ArcGIS Hub (`city_opendata`, `city_recreation`, `city_permits`) | OGC records search `/api/search/v1/collections/all/items` for six hub cities: Mississauga `opendata-mississauga.hub.arcgis.com` (also `data.mississauga.ca`), Brampton `geohub-brampton.opendata.arcgis.com`, London `opendata.london.ca`, Barrie `opendata.barrie.ca` (top permit hit: “Active Issued Permits 2018 to Present”), Milton `discover-milton.hub.arcgis.com`, Victoria `opendata.victoria.ca`. Hub item URLs are returned as links only, never fetched. |
| Directory / BC Transit (`city_opendata`) | Whitehorse `https://data.whitehorse.ca/` is a dated-download directory page (shapefile/KML/DWG links, no search API) — parsed live into normalized datasets, filtered locally by query. Kamloops transit open data comes from the BC Transit open-data page (`www.bctransit.com/open-data/`), grouping links under the Kamloops system table row (GTFS static data, real-time feeds, stops/routes CSV/Shapefile/KML). |
| No verified API | Quebec City (`donnees.ville.quebec.qc.ca` timed out on probe; no DNS for an `opendata.` host), Yellowknife, Caledon, Halton Hills and Sarnia had no verifiable searchable open-data API on 2027-01-02. These degrade honestly to parsed contact/news plus a landing deep link and an explicit empty dataset list — never invented datasets. |
| Recreation portals (`city_recreation`) | Account-based portals are **deep links only — never logged into or booked through**: Mississauga/Regina/Barrie Active Communities (ActiveNet), London/Sarnia/Halton Hills/Milton/Whitehorse PerfectMind (Xplor), extracted live from each city's recreation landing page when possible, else the configured public portal URL. Facility highlights come from a bounded ArcGIS Hub records search (`q=facility`, filtered to facility-named items) for hub cities; empty elsewhere. |
| Permits (`city_permits`) | Deep links to each city's permit pages (searching/applying happens on the city site). Live permit records: bounded SODA queries for Calgary/Edmonton (newest first; with `--query`, an address-contains `$where`). CKAN permit datasets for Toronto/Montreal/Regina; permit-named Hub/ODS items for Mississauga/Brampton/London/Barrie/Milton/Victoria/Vancouver. Halton Hills permits deep-link its `mycityportal.haltonhills.ca` portal. |

Known live caveats (2027-01-02): `vancouver.ca` returns a bot-wall (HTTP 403
“Just a moment…”) from the verification environment, so Vancouver contact/news
tools label that error while its ODS open-data API answers normally. London's
homepage likewise returned 403 once during probing, but its contact/newsroom/
recreation pages answered 200 on direct fetch. `donnees.ville.quebec.qc.ca`
timed out repeatedly. Toronto's contact/home pages are JavaScript shells in
static HTML (only the “311 Toronto” short-code is present), so Toronto
`city_info` honestly returns `null` fields rather than guessing. The plugin
tolerates all of these per city (status/digest label them).

## Tools (toolset `canada-cities`)

- `canada_status` — per-city reachability + portal-type matrix: homepage fetch
  per city (title, phone found), `portal_type`/`portal_label` per city, CKAN
  `rows=1` / Socrata `limit=1` dataset counts, and summary counts by portal
  type. Unreachable cities are `reachable=false` with a labelled `error`
  instead of raising.
- `city_info(city)` — `address, phone, fax, email, hours, page_title` parsed
  live from the contact page (homepage fallback), `source_url(s)`, cache
  meta. Unknown fields are `null`.
- `city_news(city, limit=5)` — `title, url, date, date_label, excerpt` items
  in listing order (usually newest first); `limit` 1–25.
- `city_recreation(city, limit=10)` — `registration_landing_url`,
  `registration_portal_url`, `account_required`, `account_note`,
  `facility_highlights[]` (ArcGIS Hub cities only; empty elsewhere, never
  invented) and labelled `errors`/`partial`.
- `city_permits(city, query="")` — `permit_search_url` (deep link only),
  `portal_type`, `ckan_org` (CKAN cities), `socrata_dataset` +
  `permits_api_url` + bounded `permit_records[]` (Calgary/Edmonton; `query`
  is an address-contains filter), and open permit `datasets[]` filtered to
  permit-named items everywhere else.
- `city_opendata(city, query="", limit=10)` — unified normalized
  `datasets[]` (`title, name, organization, url, updated, notes_excerpt,
  formats, resources[], source`) from the city's CKAN/Socrata/ODS/Hub/
  directory/BC Transit portal, plus per-source sections (`ckan`, `socrata`,
  `ods`, `arcgis_hub`, `directory`) and `portal{type, label, configured,
  landing_url, search_url}`. No-API cities return an explicit empty list.
- `canada_digest(limit_per_city=3)` — combined latest news across all 19
  cities: per-city sections with `ok/error`, `total_items`, `partial`.
  If every city fails, the tool returns a `ToolError`.

City arguments accept the canonical slugs (`toronto`, `montreal`,
`mississauga`, `calgary`, `edmonton`, `quebec-city`, `yellowknife`,
`whitehorse`, `brampton`, `caledon`, `milton`, `regina`, `vancouver`,
`victoria`, `kamloops`, `halton-hills`, `london`, `sarnia`, `barrie`) with
forgiving aliases (`Québec`, `ville de Québec`, Georgetown for Halton Hills,
`city of toronto`, `toronto.ca`, …; accents and punctuation are normalized).
Unknown cities return a clean `unknown_city` error listing the supported slugs.

CLI: `eva canada-cities status|info|news|recreation|permits|opendata|digest`
with `--json` on **every** subcommand. `info|news|recreation|permits|opendata`
take a `<city>` positional (aliases accepted); `news`/`recreation` take
`--limit`, `permits`/`opendata` take `--query` (`opendata` also `--limit`),
`digest` takes `--limit-per-city`.

## Settings, caching and errors

- `cache_ttl_seconds` (int, default 300; 0 disables): parsed readings are
  cached in profile plugin state. A failed refresh with an expired cache
  serves the last reading labelled `stale=true` with `cache_error`.
- `request_timeout_seconds` (int, default 20, range 1–120).
- `socrata_app_token` (str, optional): sent only as the `X-App-Token` header
  for Calgary/Edmonton SODA/catalog requests; never echoed in output, logs,
  or URLs (`canada_status` reports only `socrata_app_token_configured`).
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
- Read-only HTTPS GETs to the 19 city hosts (with `www.` variants) and the
  per-city open-data hosts (`open.toronto.ca`,
  `ckan0.cf.opendata.inter.prod-toronto.ca`, `donnees.montreal.ca`,
  `data.calgary.ca`, `data.edmonton.ca`, `api.us.socrata.com`,
  `opendata.vancouver.ca`, `openregina.ca`,
  `opendata-mississauga.hub.arcgis.com`, `data.mississauga.ca`,
  `geohub-brampton.opendata.arcgis.com`, `discover-milton.hub.arcgis.com`,
  `opendata.london.ca`, `opendata.barrie.ca`, `opendata.victoria.ca`,
  `data.whitehorse.ca`, `www.bctransit.com`, `newsroom.calgary.ca`) only —
  `allowed_hosts` is enforced before every request, with a guarded redirect
  handler on the stdlib fallback. Tool arguments never carry URLs. No
  accounts, credentials (beyond the optional Socrata app token header),
  telemetry, subprocesses or background polling.
- The plugin **never logs in, books recreation programs, or submits permit
  forms**: those portals are deep links only.

## Tests

Offline fixture tests (synthetic city pages, RSS, CKAN/Socrata/Hub/ODS/
directory JSON+HTML; invented `example.org` contacts, no network):

```
cd /srv/eva-market/plugins/canada-cities-desk && HERMES_HOME=/srv/eva-home/cache/scratch/skillcheck/home PYTHONPATH=/srv/eva-agent uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 pytest -q tests
```
