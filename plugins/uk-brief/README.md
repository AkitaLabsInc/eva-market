# uk-brief

Eva plugin `uk-brief` — UK public-data lookups with Open Government Licence attribution.
Toolset `uk-brief`: `uk_status`, `uk_gov_search`, `uk_company`, `uk_flood`, `uk_crime`.
CLI: `eva uk status|gov|company|flood|crime`.

## Sources — probed 2027-01-02

| Source | Endpoint | Status |
|---|---|---|
| GOV.UK search | `GET https://www.gov.uk/api/search.json?q=&count=&fields=...` | **Verified live.** HTTP 200 JSON with `total`, `results[]` (title, link, description, format, public_timestamp, organisations, content_store_document_type). |
| Companies House search | `GET https://api.company-information.service.gov.uk/search/companies?q=&items_per_page=` | **Endpoint verified; needs API key.** HTTP 401 without credentials (as expected). HTTP Basic auth: username = `companies_house_api_key`, password blank. |
| Environment Agency flood-monitoring | `GET https://environment.data.gov.uk/flood-monitoring/id/floods` | **Verified live.** HTTP 200 with `min-severity=3`, and with `lat=&long=&dist=`. Parameter names are `min-severity`, `lat`, `long`, `dist` — `min_severity`/`limit` are rejected with HTTP 400. Floods cover England only (Beta service). |
| UK Police API | `GET https://data.police.uk/api/crimes-street/all-crime?lat=&lng=&date=YYYY-MM` | **Verified live.** HTTP 200; a central-London month returned ~1 MB (hundreds of crimes), so the tool summarizes counts and a small sample. Covers England, Wales and Northern Ireland (not Scotland). |

## Tools

- `uk_status(probe?)` — source notes, settings (whether the Companies House key is
  configured — never the key), attribution; `probe: true` makes one light request per
  source and reports reachability without raising.
- `uk_gov_search(query, limit=5)` — GOV.UK guidance/publications/news; returns
  `{query, total, count, results, ...}` with title, url, description, format, updated,
  organisations, document_type.
- `uk_company(query, limit=5)` — Companies House search. Missing
  `companies_house_api_key` → `missing_setting` ToolError; invalid key → `unauthorized`.
  Returns name, company_number, status, type, created, ceased, address, description and
  the public company page URL.
- `uk_flood(lat?, lon?, radius_km?, min_severity?, limit=20)` — EA flood warnings near a
  point (`lon` is sent as `long`; `radius_km` becomes `dist`) or all warnings, optionally
  `min_severity` 1–4 (sent as `min-severity`). Ordered most severe first; messages capped
  at 600 characters.
- `uk_crime(lat, lng, month?, sample_limit=3)` — street-level crime summary: `total`,
  `by_category`, `top_streets` and a small anonymized `sample`; avoids returning the
  whole multi-hundred-record payload.

## Settings

- `companies_house_api_key` — Companies House API key (required by `uk_company` only;
  sent only to api.company-information.service.gov.uk; never echoed).
- `timeout_seconds` — per-request timeout, default 20 (1–60).
- `default_flood_radius_km` — default radius for `uk_flood`, 1–100 (20).

## CLI

```
eva uk status [--probe] [--json]
eva uk gov <query> [--limit N] [--json]
eva uk company <query> [--limit N] [--json]
eva uk flood [--lat F --lon F] [--radius KM] [--min-severity 1-4] [--limit N] [--json]
eva uk crime --lat F --lng F [--month YYYY-MM] [--sample-limit N] [--json]
```

## Behaviour, limits and attribution

- HTTPS only, fixed base URLs, per-request timeout, 8 MB response cap, redirects refused.
  No telemetry, cache or subprocesses.
- Query strings are URL-encoded; `month` must be `YYYY-MM` and not in the future.
- Attribution: **Contains public sector information licensed under the Open Government
  Licence v3.0** (`https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/`).
  Every result includes `attribution` and `licence_url`; EA results also pass through the
  feed's `meta` (publisher, licence, documentation, version).
- Companies House data reflects filings and may lag; GOV.UK descriptions are index
  snippets — open the source URL for the authoritative page.
- Crime data is aggregated; no names or personal data are returned. Police data can lag
  one to two months; omitting `month` asks the API for its latest available month.

## Tests

Offline only (fake fetcher injected into the store / monkeypatched `urllib_fetch`):

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/uk-brief/tests -q
```
