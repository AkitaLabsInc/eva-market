# tender-watch

Tender Watch for Eva — EU public procurement notices from TED and awarded US federal
contract spending from USAspending. Both sources are public and keyless.

- **Tools** (toolset `tender`): `tender_status`, `tender_eu`, `tender_us`
- **CLI**: `eva tender status | eu | us`
- **Sources**: TED Search API v3 (`api.ted.europa.eu`), USAspending (`api.usaspending.gov`)
- **Requires**: Eva `>=1.1.0`; standard library only

## Sources (verified live 2027-01-02)

| Source | Request | Auth |
|---|---|---|
| EU TED notices | `POST https://api.ted.europa.eu/v3/notices/search` with JSON `{query, fields, limit, page}` | none; optional `X-API-Key` header when `ted_api_key` is set |
| USAspending awards | `POST https://api.usaspending.gov/api/v2/search/spending_by_award/` with JSON filters/fields | none |

TED notes:
- The endpoint is **POST-only** (GET returns 405). The Search API is publicly accessible
  without authentication; the optional `ted_api_key` setting is sent as `X-API-Key` if a
  deployment or proxy requires a key.
- The query is TED's expert syntax. This plugin builds
  `FT ~ "<query>" [AND buyer-country = XXX] [AND classification-cpv = <cpv>] SORT BY publication-number DESC`.
  A bare word is not a valid expert query upstream, so the plugin always wraps the query
  in `FT ~ "..."` and escapes quotes/backslashes.
- Requested fields were accepted by the live API: `publication-number`, `notice-title`,
  `buyer-name`, `buyer-country`, `publication-date`, `notice-type`, `classification-cpv`,
  `deadline-receipt-tender-date-lot`, `deadline-receipt-request`, `estimated-value-lot`,
  `links`. `estimated-total-value` is not a supported field name (use `estimated-value-lot`).
- `notice-title`, `buyer-name` and `links.html` are multilingual maps; the plugin prefers
  the English (`eng`/`ENG`) value and falls back to the first available language.

USAspending notes:
- `spending_by_award` returns **awarded** federal contracts (award type codes `A`–`D`),
  sorted by award amount descending. It is not a feed of open solicitations or forecasts.
- The response carries `page_metadata.hasNext`; there is no total count in this endpoint.

## Tools

### `tender_status`

Sources, URLs, settings, key-configured flags and limits. No network request, no key echoed.

### `tender_eu`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string | required | Full-text search terms (max 200 chars) |
| `country` | string \| null | `null` | 3-letter buyer country code (ISO alpha-3, e.g. `FRA`, `DEU`, `POL`) |
| `cpv` | string \| null | `null` | CPV code or prefix, 2–8 digits (e.g. `45`, `45000000`); prefixes shorter than 8 digits get `*` |
| `limit` | int 1–100 | `10` | Maximum notices (clamped) |

Returns `{source: "ted", query: {text, country, cpv, expert_query}, limit, page, total,
count, timed_out, notices}`. `total` is TED's `totalNoticeCount`.

Each notice: `publication_number, title, buyer, buyer_countries, publication_date (YYYY-MM-DD),
notice_type, cpv_codes (deduped), deadline_date, deadline_timestamp, estimated_value, url`.
`estimated_value` is the first `estimated-value-lot` number (currency not supplied by that
field); `deadline_timestamp` is the raw `deadline-receipt-request` value. Empty notices are
a normal answer.

### `tender_us`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `keyword` | string | required | Keyword phrase (max 200 chars) |
| `limit` | int 1–100 | `10` | Maximum awards (clamped) |

Request body: `filters: {keywords: [keyword], award_type_codes: ["A","B","C","D"]}`, fields
`Award ID, Recipient Name, Award Amount, Description, Start Date, End Date, Awarding Agency,
Awarding Sub Agency, Contract Award Type, generated_internal_id`, `page: 1`, `limit`,
`sort: "Award Amount"`, `order: "desc"`, `subawards: false`.

Returns `{source: "usaspending", keyword, limit, count, has_more, awards, note}`. Each
award: `{award_id, recipient_name, award_amount, description, start_date, end_date,
awarding_agency, awarding_sub_agency, contract_award_type, internal_id}`.

## Errors

Tools return `ToolError` with `details.reason`: `invalid_arguments` (empty/overlong query,
bad country or CPV), `invalid_query` (TED 400, includes upstream message), `auth` (401/403),
`rate_limited` (429), `http`, `network`, `parse`, `blocked_url`. CLI failures print
`✗ <message>` and exit 1.

## CLI

```bash
eva tender status [--json]
eva tender eu "water treatment" [--country POL] [--cpv 45] [--limit 10] [--json]
eva tender us "water monitoring" [--limit 10] [--json]
```

## Settings

| Key | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `20` | Per-request timeout, 1–120 s |
| `ted_api_key` | `""` | Optional `X-API-Key` value for TED; not required (Search API is public) and never echoed |

No API key is required for either source.

## Disclosure and limits

- **Fixed hosts only**: `api.ted.europa.eu` and `api.usaspending.gov` over HTTPS with stdlib
  `urllib`, a 20 s default timeout and a plugin User-Agent (`Eva Tender Watch/0.1`). Request
  bodies are JSON built from fixed field names and the user's search terms; no URL is ever
  accepted from tool arguments. No redirects are followed to other hosts by plugin code
  (stdlib behaviour on redirects is out of this plugin's control; only fixed HTTPS URLs are
  ever constructed).
- **No local storage, no telemetry, no subprocesses, no background jobs.**
- **Limits**: `limit` is clamped to 1–100. TED `total` is the upstream notice count, which
  can be large; only the first page is fetched.
- **Data caveats**: TED notices are the official EU journal and can be modified or
  corrected (`notice-type` values such as `can-standard`, `can-modif`). `timed_out: true`
  means TED's search timed out and results may be partial. USAspending amounts are as
  awarded and may be modified later; `description` text is as published and can be long.
  Neither source is legal or procurement advice.

## Tests

Fully offline: an injected `FakeFetcher` returns canned JSON; no network is used.

```bash
cd /path/to/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /path/to/eva-market/plugins/tender-watch/tests -q
```

Coverage: manifest/tool/CLI declarations, TED expert query construction and escaping,
notice normalisation, header and limit handling, USAspending body/parsing, upstream error
mapping, status, tool `ToolError` returns and CLI exit codes.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()`, tool declarations, `TOOLSET = "tender"` |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Settings, urllib fetcher, TED/USAspending calls and parsing, `TenderError` |
| `cli.py` | `eva tender …` command registration and formatting |
| `plugin.yaml` | Manifest and config schema |
| `tests/` | Offline pytest suite |
