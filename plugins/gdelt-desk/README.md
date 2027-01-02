# gdelt-desk

Eva plugin `gdelt-desk` — global news discovery through the keyless GDELT DOC 2.0 API.
See `plugin.yaml` for the manifest.

## Endpoint (live-verified 2027-01-02)

`GET https://api.gdeltproject.org/api/v2/doc/doc?query=...&mode=artlist&format=json&maxrecords=...&timespan=...&sort=...`

The live check returned `{"articles": [{url, url_mobile, title, seendate, socialimage,
domain, language, sourcecountry}, ...]}` for `query=earthquake`, `maxrecords=3`,
`timespan=24H`, `sort=hybridrel`. GDELT rate-limits to one request every 5 seconds
(HTTP 429 with a "Please limit requests to one every 5 seconds" body) — rapid probes on
2027-01-02 hit 429, and a filtered country/timespan probe could not be completed for
that reason; operator syntax below follows GDELT's published documentation.

The GDELT GEO 2.0 endpoint `https://api.gdeltproject.org/api/v2/geo/geo` returned HTTP
404 on 2027-01-02, so `gdelt_geo` is intentionally omitted. The plugin exposes two tools.

## Tools (toolset `gdelt-desk`)

- `gdelt_status` — endpoint, verification, query syntax hints, timespans, sorts,
  maxrecords, rate limit, GEO omission and caveats. No network.
- `gdelt_search` — `query` (required), `timespan` `15min|1h|24h|7d` (default `24h`),
  `maxrecords` 1–50 (default 20; capped locally at 50), `sort` `hybridrel|datedesc`
  (default `hybridrel`), optional `country` 3-letter code appended as
  ` sourcecountry:CODE`.

Sends `query`, `mode=artlist`, `format=json`, `maxrecords`, `timespan` and `sort` with
`urlencode`. Articles are normalized to `{title, url, domain, seendate, language,
sourcecountry, socialimage?}`: only valid http/https URLs are kept, duplicates by URL
are dropped, titles have HTML stripped/entities decoded and are capped at 300
characters, `seendate` (`20270102T080000Z`) becomes `2027-01-02T08:00:00Z` when
parseable, and `socialimage` is included only when it is a valid http/https URL.
`sourcecountry` is GDELT's outlet-country label (e.g. `Turkey`), not a code.

HTTP 429 becomes a `ToolError` with reason `rate_limited`; other upstream, network and
JSON problems become `ToolError`s with a reason. Nothing is fabricated or cached.

CLI: `eva gdelt status | search` (both support `--json`; CLI errors print `✗ …` and exit
1). `search` takes `--query`, `--timespan`, `--max-records`, `--sort`, `--country`.

## Caveats and disclosure

GDELT is a public news index, **not fact-checked**: titles, outlet country, language
and theme metadata are GDELT's own classifications. Duplicates, syndicated copies,
paywalls, machine translations and sensational coverage are possible; `seendate` is
GDELT's first-seen UTC time, not necessarily publication time. Results are capped and
ranked by the chosen sort. Verify claims against the linked article and independent
sources.

Read-only HTTPS GET requests with stdlib `urllib`, timeout, `urlencode` and a
descriptive User-Agent to the single fixed GDELT DOC host; tool arguments never carry
URLs. No API keys, cache, database, telemetry, subprocesses or background polling.

## Tests

From the Eva checkout:

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/gdelt-desk/tests -q
```
