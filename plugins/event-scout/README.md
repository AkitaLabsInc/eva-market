# event-scout

Eva plugin `event-scout` — live events, concerts, sports, theatre and venues through the
Ticketmaster Discovery API v2 (`https://app.ticketmaster.com/discovery/v2/`). Four tools
(toolset `event-scout`: `event_status`, `event_search`, `event_detail`, `event_venues`)
and `eva event status|search|detail|venues`.
Tests: `cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/event-scout/tests -q`.

## API key and live verification (2027-01-02)

**A free Ticketmaster Discovery API key is required.** Verified live from this host on
2027-01-02:

- `GET https://app.ticketmaster.com/discovery/v2/events.json?keyword=concert&size=1`
  with no `apikey` returned **HTTP 401** —
  `Failed to resolve API Key variable request.queryparam.apikey`.
- The same endpoints with an invalid `apikey` returned **HTTP 401** —
  `Invalid ApiKey` / `oauth.v2.InvalidApiKey`. This also held for
  `GET /discovery/v2/events/{id}.json` and `GET /discovery/v2/venues.json`, including a
  URL carrying every event-search parameter (`keyword`, `city`, `stateCode`,
  `countryCode`, `classificationName`, `startDateTime`, `endDateTime`, `size`, `page`,
  `sort=date,asc`) plus `dmaId` probe variants.
- The Discovery API 2.0 documentation pages were fetched on 2027-01-02 and confirm:
  - Event search: `GET /discovery/v2/events.json` with `apikey`, `keyword`, `city`,
    `stateCode`, `countryCode`, `classificationName` (array), `startDateTime`,
    `endDateTime`, `size`, `page`, `sort` (`date,asc` is an allowed value) and `dmaId`.
  - Event detail: `GET /discovery/v2/events/{id}` (JSON form `/{id}.json`).
  - Venue search: `GET /discovery/v2/venues.json` with `apikey`, `keyword`, `countryCode`,
    `stateCode`, `latlong`/`radius`/`unit`, `geoPoint`, `size`, `page` and `sort`.
  - Deep paging: only the first 1000 items are retrievable (`size * page < 1000`).
  - Rate limits: the Getting Started page says 5000 calls/day and 5 requests/second; the
    FAQ says 5000/day and 2 requests/second (both pages fetched 2027-01-02).
  - **Venue `city` caveat:** the official venue-search parameter table does **not** list
    `city`, although some third-party specs and examples use it. This plugin sends `city`
    and also filters returned venues by city client-side; an empty city result includes a
    note explaining this.
- Register for a free key at <https://developer-account.ticketmaster.com/user/register>.
- **Not live-verified:** authenticated HTTP 200 responses (no key was available in this
  environment). Response field normalization follows the published Discovery API v2
  schema (`_embedded.events`/`venues`, `dates.start.*`, `classifications`, `priceRanges`,
  `images`, `_links`) and handles missing fields defensively.

Set the key in `plugins.entries.event-scout.settings.ticketmaster_api_key` or export
`TICKETMASTER_API_KEY` (the setting wins when both are present). The key is sent only as
the `apikey` query parameter to `app.ticketmaster.com` and is redacted from every error
message; results, status output and the CLI never echo it.

## Tools

- `event_status` — no network. Returns `{ok, plugin, version, toolset, tools, provider,
  api_name, api_version, base_url, endpoints, key_configured, key_source, requires_key,
  key_setting, key_env_var, key_signup_url, docs_url, terms_url, settings, limits,
  attribution, notes}`. `key_configured` is true when a key is present from `settings` or
  `env`; the value is never returned.
- `event_search` — optional `keyword` (≤120 chars), `city` (≤100), `state` (code such as
  `ON`/`NY`, sent as `stateCode`), `country` (two-letter ISO code, sent as `countryCode`;
  **no default**, omit for global results), `classification` (`music`, `sports`,
  `arts&theatre`, `family`, `film`, `miscellaneous` aliases mapped to Ticketmaster segment
  names, or a direct name such as `Comedy`, sent as `classificationName`),
  `start_date`/`end_date` (`YYYY-MM-DD`, sent as `startDateTime=...T00:00:00Z` and
  `endDateTime=...T23:59:59Z`), `limit` (1–50, default 20), `page` (0-based, `limit * page
  < 1000`). Always sends `sort=date,asc`. Returns `{ok, source, api_version, query, count,
  returned_by_api, skipped, events, page, fetched_at, attribution, terms_url, note}`;
  each event is `{id, name, type, classification, date_local, time_local, date_utc,
  timezone, status, venue: {name, city, state, country, lat, lon} | null, attractions:
  [names], price_range: {min, max, currency, type} | null, url, image}`. Empty results are
  a normal success with `events: []` and an honest note.
- `event_detail` — `id` (Ticketmaster event id, letters/digits/`-`/`_`, ≤64 chars). Calls
  `GET /discovery/v2/events/{id}.json`. Returns `{ok, source, api_version, event,
  fetched_at, attribution, terms_url, note}`. `event` includes the search fields plus
  `description`, `info`, `please_note`, rich `dates` (`start`/`end` local date/time, UTC,
  TBA/TBD flags, timezone, status, `span_multiple_days`), full `venue` (id, address,
  city/state/country and names, postal_code, lat/lon, timezone, url, upcoming_events),
  `attractions` as objects (`id`, `name`, `url`, `classification`), `price_ranges`,
  `images` and `classifications`. A 404 returns `ToolError` with `reason="not_found"`.
- `event_venues` — `keyword` and/or `city` (at least one required), `limit` (1–50, default
  20), `page` (0-based, `limit * page < 1000`). Normalizes each venue to `{id, name, type,
  url, address, city, state, state_name, country, country_name, postal_code, lat, lon,
  timezone, upcoming_events}`; with `city`, keeps only matching city names client-side and
  reports `filtered_out`. Empty results are a normal success with `venues: []` and a note.

All tools return `hermes_sdk.ToolError` (never raise) with `details.reason` in
`missing_key`, `invalid_arguments`, `http`, `network`, `too_large`,
`bad_upstream_response`, `not_found` or `error`.

## CLI

```
eva event status [--json]
eva event search [--keyword TEXT] [--city CITY] [--state CODE] [--country CODE]
                 [--classification NAME] [--start-date YYYY-MM-DD]
                 [--end-date YYYY-MM-DD] [--limit N] [--page N] [--json]
eva event detail --id ID [--json]
eva event venues [--keyword TEXT] [--city CITY] [--limit N] [--page N] [--json]
```

Errors exit 1 with a `✗ …` line; `--json` prints the same payloads the tools return. The
root `event` was checked statically against eva-market plugin CLI roots and Eva's built-in
parser commands on 2027-01-02 and is not used elsewhere.

## Ticketmaster terms, attribution and privacy

- Ticketmaster **General Terms of Use** (last updated June 27, 2023,
  <https://developer.ticketmaster.com/support/terms-of-use/>): Event Content (event name,
  dates, times, venue name and other event information) is owned by the organizers and/or
  Ticketmaster. Comply with Ticketmaster's Terms of Use and branding guide; do not build
  an app that replicates or replaces Ticketmaster.com/apps; do not sell, lease, sublicense
  or derive revenue from the API except through Ticketmaster's affiliate program; cache or
  store Event Content only for reasonable periods and remove it within 24 hours when the
  owner asks; do not make calls that are not primarily in response to direct user actions.
- Every tool response carries `attribution` and `terms_url`; show Ticketmaster attribution
  and link to the official ticket page when presenting event data. Event links and images
  come from Ticketmaster and should not be hotlinked as generic image hosting.
- Privacy: the plugin stores no personal data, creates no database/cache files and uses no
  cookies, telemetry, background polling or subprocesses. Each call sends only the search
  filters or event id you supply plus the API key over HTTPS GET to `app.ticketmaster.com`.
- Event data may change or be cancelled at any time; confirm date, time, venue, pricing
  and availability with the official venue or ticket link. Ticketmaster coverage varies by
  country, market and source (Ticketmaster, Universe, FrontGate, TMR).

## Settings

- `ticketmaster_api_key` (secret, default `""`) — free Discovery API v2 key; falls back to
  `TICKETMASTER_API_KEY`.
- `request_timeout_seconds` (int, default 15, 1–120) — per-request HTTPS timeout.

## Files

`plugin.yaml`, `__init__.py`, `store.py`, `tools.py`, `cli.py`, `assets/banner.png`,
`tests/`. Production code uses only the Python standard library (`urllib`, `json`, `os`,
`re`, `math`, `time`, `datetime`); no subprocesses, extra dependencies, telemetry or
storage.
