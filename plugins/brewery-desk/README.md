# brewery-desk

Eva plugin `brewery-desk` — keyless brewery discovery backed by **Open Brewery
DB**. Toolset `brewery`; CLI `eva brewery status|search|detail|types`. See
`plugin.yaml` for the manifest.

No API key, no account actions, no telemetry, subprocesses or disk writes.
Read-only HTTPS GETs with stdlib `urllib` only, a descriptive User-Agent,
per-request timeout (`request_timeout_seconds`, default 20, 5-120), 4 MiB
response cap and redirect detection.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `brewery_status` | none (no network) | `{ok, plugin, source, base_url, site, keyless, verified_on, timeout_seconds, tools, endpoints, coverage, rate_limits, rate_limit_notes, licensing, caveats, verified_notes, responsible_use}`. |
| `brewery_search` | `query?`, `city?`, `state?`, `country?`, `type?`, `postal?`, `limit?` (1-25, default 10) — at least one filter required | `{source, endpoint: "search"\|"list", filters, count, limit, has_more, results: [{id, name, type?, address?, city?, state?, postal?, country?, lat?, lon?, phone?, website?}], fetched_at, notes}`. |
| `brewery_detail` | `id` (UUID or 3-64 char id) | `{id, name, type?, address?, address_2?, address_3?, city?, state?, state_province?, postal?, country?, lat?, lon?, phone?, website?, api_url, source, fetched_at, notes}`. Unknown id → `not_found` tool error. |
| `brewery_types` | none (no network) | `{source, verified_on, count, types: [{value, description, documented, deprecated}], documented_filter_values, extra_observed_values, notes}`. |

Search details:

- `query` matches **brewery names** (partial, case-insensitive). Used alone it
  calls `GET /v1/breweries/search?query=...`; combined with any location/type/postal
  filter it calls the list endpoint with `by_name=...` (live-verified partial
  matching) plus the other filters.
- `state` must be the **full state/province name** (`New York`, `Ontario`); a
  two-letter abbreviation is rejected with `invalid_state` before any request.
- `type` must be one of the values from `brewery_types`: `micro`, `nano`,
  `regional`, `brewpub`, `large`, `planning`, `bar`, `contract`, `proprietor`,
  `closed`, plus `taproom`, `cidery`, `beergarden` (observed in the live dataset
  and accepted by the filter).
- `limit` caps the returned rows (1-25). The plugin requests `limit + 1` from the
  API to set `has_more` without a second call.
- Normalized rows use `type` for `brewery_type`, `address` for `address_1`,
  `state` for `state_province` (falling back to the deprecated `state`), `postal`
  for `postal_code`, `website` for `website_url` (http/https only), and numeric
  `lat`/`lon` when valid. Missing fields are omitted.
- `brewery_detail` adds `address_2`/`address_3`/`state_province` when present and
  `api_url` (`https://api.openbrewerydb.org/v1/breweries/{id}`).

Handlers return `hermes_sdk.ToolError` (never raise) with reasons
`missing_filter`, `invalid_query`, `invalid_city`, `invalid_state`,
`invalid_country`, `invalid_type`, `invalid_postal`, `invalid_limit`,
`invalid_id`, `not_found`, `invalid_filter`, `bad_request`, `rate_limited`,
`http_error`, `network_error`, `response_too_large`, `invalid_response`,
`invalid_url` and `internal_error`.

## CLI

```
eva brewery status [--json]
eva brewery search [query] [--city CITY] [--state STATE] [--country COUNTRY]
                   [--type TYPE] [--postal CODE] [--limit N] [--json]
eva brewery detail <id> [--json]
eva brewery types [--json]
```

Errors print `✗ …` and exit 1. `--json` gives machine-readable output.

## Endpoints (live-verified 2027-01-02 UTC)

Base: `https://api.openbrewerydb.org/v1`. Docs:
`https://www.openbrewerydb.org/documentation`.

### `GET /v1/breweries` — 200

Filters: `by_name`, `by_city`, `by_country`, `by_dist`, `by_ids`, `by_state`
(full name only), `by_postal`, `by_type`, `page`, `per_page` (max 200), `sort`.
Response is a JSON array. Live row shape:

```json
{"id": "ae7b3174-8be8-4d53-a3a5-9b8240970eea", "name": "'s Antla Brauwirtshaus",
 "brewery_type": "brewpub", "address_1": "Amtsgerichtsstraße 21",
 "address_2": null, "address_3": null, "city": "Kronach",
 "state_province": "Bayern", "postal_code": "96317", "country": "Germany",
 "longitude": 11.324259, "latitude": 50.2418256,
 "phone": "+49 9261 5045950", "website_url": "http://www.antla.de",
 "state": "Bayern", "street": "Amtsgerichtsstraße 21"}
```

Verified filters: `by_city=toronto&per_page=2` → 2 Canadian brewpub rows
(`3 Brewers`, `Amsterdam Barrel House`, Ontario); `by_state=New%20York` → 200;
`by_type=micro` → 200; `by_name=Dog&per_page=3` → partial matches (`2 Dogz and A
Guy Brewing`, `Alpine Dog Brewing Co`, `Bad Bulldogs Brewery`).
`state` and `street` are deprecated aliases for `state_province` and `address_1`.

**Invalid filter values redirect.** `by_state=NY` and `by_type=bogus` returned
**HTTP 302 to `https://api.openbrewerydb.org/`**, not a 4xx JSON error. Because
`urllib` follows redirects by default, `fetch_json` compares the final response
URL with the requested `/v1/breweries...` path and raises `invalid_filter` instead
of parsing the HTML homepage.

### `GET /v1/breweries/search?query=` — 200

Partial, case-insensitive match against brewery **names**. `query=dog&per_page=3`
returned matching rows (for example `Dog & Pony Alehouse and Grill`, type
`closed`, Renton WA). Returns `[]` when nothing matches. `GET
/v1/breweries/autocomplete?query=dog` returned **HTTP 301** to
`/v1/breweries/search?query=dog`; the plugin calls `/search` directly.

### `GET /v1/breweries/{id}` — 200

Returns one brewery object in the same shape as a list row. An unknown UUID
returned an **HTML 404** page (the plugin maps HTTP 404 to `not_found`).

### `GET /v1/breweries/meta` — 200

`{total: 12875, by_state: {...}, by_type: {...}, by_city: {...}, by_country: {...}}`
on 2027-01-02. Not exposed as a tool; the verified totals appear in
`brewery_status`.

### `GET /v1/breweries/random` — documented, not a tool

`?size=` returns a random brewery (object by default, array when `size > 1`).
The plugin surface is kept at four tools (`status`, `search`, `detail`, `types`).

## by_type values

Docs list ten values for `by_type`: `micro`, `nano`, `regional`, `brewpub`,
`large` (deprecated), `planning`, `bar` (deprecated), `contract`, `proprietor`,
`closed`. The live dataset also contains `taproom` (107 entries), `cidery` (12)
and `beergarden` (11) per the README stats updated 2026-12-31, and all three
returned HTTP 200 with `by_type` on 2027-01-02. `by_type=field` returned the 302
redirect. `brewery_types` marks the three extra values `documented: false`.

## Coverage, licensing and caveats

- **Community-maintained directory.** Dataset README stats (updated 2026-12-31):
  12,875 entries, 81.0% data completeness; **United States 8,476 (65.8%)**,
  Germany 1,447, Netherlands 841, Australia 514, Belgium 478, Canada 283, New
  Zealand 243, South Africa 104, Portugal 72, Ireland 70, Finland 68, England 62,
  South Korea 62. Many countries have only a handful of entries; absence from the
  dataset does not mean a brewery does not exist. Field completeness: address
  94%, website 89%, coordinates 88%, phone 87%.
- **Not a bar/cafe inventory.** It lists production breweries, cideries,
  brewpubs, taprooms and some bottleshops/beer gardens. It has **no hours,
  menus, tours, reservations or current operating status**, and includes
  `closed` entries — never suggest a `closed` row as a place to visit.
- **Verify before visiting.** Address, phone, website and coordinates can be
  missing or stale; call ahead or check the brewery's own site.
- **Rate limits.** The site docs say "No sign-ups, API keys, or rate limits",
  but live responses on 2027-01-02 carried `x-ratelimit-limit: 120` and
  `x-ratelimit-remaining` headers (window undocumented). The docs ask clients to
  download the bulk dataset (`breweries.json`/`.csv`/`.sql` from GitHub) instead
  of enumerating API pages. The plugin makes one request per call, caps results
  at 25 and never loops.
- **Licensing.** The `openbrewerydb/openbrewerydb` repository LICENSE is **MIT**
  (checked 2027-01-02); the site calls the data free and open-source. Attribute
  Open Brewery DB and link to https://www.openbrewerydb.org/ when reusing data.
  (No ODbL claim is made here — the repository license is MIT.)
- **Responsible use.** A discovery aid for local browsing and trip planning, not
  alcohol promotion. Respect the legal drinking age and local rules; don't drink
  and drive.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/brewery-desk/tests -q
```
