# lobby-desk

Eva plugin `lobby-desk` — U.S. federal lobbying disclosures through the Senate
Office of Public Records [Lobbying Disclosure Act (LDA) REST API v1](https://lda.gov/api/v1/).
Toolset `lobby-desk`; CLI `eva lobby status|search|detail|registrants`. See
`plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `lobby_status` | none | `{ok, plugin, version, toolset, tools, verified_on, keyless, key_required, auth_required, auth_configured, auth_source, auth, source, endpoints, coverage, limits, rate_limits, timeout_seconds, attribution, caveats, notes}`. No network. |
| `lobby_search` | optional `query` (1-150 chars); `match` `any` (default) \| `client` \| `registrant` \| `lobbyist`; optional `year` (2019-current); optional `filing_type` (LDA code); `limit` (1-25, default 10); `page` (1-100, default 1) | `{ok, query, match, year, filing_type, limit, page, count, total_results, has_more, api_counts, results, notes, attribution, fetched_at}`. Each result: `{id, client_name, client_id, registrant_name, registrant_id, filing_year, filing_period, filing_period_label, filing_type, filing_type_label, income, expenses, dt_posted, url}`. |
| `lobby_detail` | `id` (filing UUID from `lobby_search`) | `{ok, id, client, client_id, client_description, client_state, client_country, registrant, registrant_id, house_registrant_id, registrant_description, year, period, period_label, type, type_label, income, expenses, expenses_method, expenses_method_label, lobbyists, lobbyist_count, issues, issue_count, posted_by, dt_posted, termination_date, foreign_entities, affiliated_organizations, conviction_disclosures, url, api_url, notes, attribution, fetched_at}`. |
| `lobby_registrants` | optional `query` (1-150 chars); `limit` (1-25, default 10); `page` (1-100, default 1) | `{ok, query, limit, page, count, total_results, has_more, results, notes, attribution, fetched_at}`. Each registrant: `{id, name, house_registrant_id, description, city, state, country, contact_name, dt_updated, url}`. |

### Behavior notes

- **Auth is optional.** Live 2027-01-02 all four endpoints answered keyless with
  no `Authorization` header. The optional `lda_api_key` secret setting or
  `LDA_API_KEY` environment variable (settings wins) is sent only to `lda.gov`
  as `Authorization: Token <key>` and raises the throttle from 15/minute to
  120/minute. It is never echoed; `lobby_status` reports only `auth_configured`,
  `auth_source` and `auth.mode` (`anonymous` or `token`). If a configured key is
  rejected (HTTP 401/403), the tool returns `auth_required` naming
  `lda_api_key` / `LDA_API_KEY` and suggests clearing the key, because public
  filing endpoints work anonymously. Free keys: <https://lda.gov/api/register/>.
- **`lobby_search` query mapping.** The API has no generic full-text parameter:
  it filters `client_name`, `registrant_name` and `lobbyist_name` separately.
  `match='client'|'registrant'|'lobbyist'` sends the single matching filter;
  `match='any'` (default) runs **three** requests (one per name field, with the
  same year/filing_type/page/limit), merges by filing UUID and sorts by
  `dt_posted` newest first. With `match='any'`, `total_results` is `null` and
  `api_counts` reports each field's API total (`client`, `registrant`,
  `lobbyist`) — per-field counts can overlap, so their sum is an upper bound on
  unique filings. Without a query the search is a single request and
  `api_counts` is `null`; `match` is ignored when `query` is omitted (a note
  says so).
- **Ordering.** Requests send `ordering=-dt_posted` (newest posted first). The
  API's default order is oldest-posted first (verified live: 2025 filings began
  at 2025-01-01T12:03:08-05:00; `-dt_posted` began at 2026-12-29T16:09:27-05:00).
- **Year.** Validated locally to 2019 through the current UTC year
  (`invalid_year`). The API itself also serves older years (2008 returned 94,010
  filings live); the 2019 floor is a plugin policy choice.
- **Filing types.** `filing_type` is upper-cased and validated against the 50
  codes returned live by `/api/v1/constants/filing/filingtypes/` (RR, RA, Q1-Q4,
  1T/1TY/1A/1AY/1@/1@Y, MM…, YY…). Invalid values are rejected locally
  (`invalid_filing_type`) because the API answers HTTP 400. `filing_type_label`
  comes from `filing_type_display`, falling back to the constants table.
- **Pagination.** `limit` maps to `page_size` (capped at 25 by the API; live
  `page_size=100` returned 25 rows). `page` is 1-based, 1-100. **An explicit
  `page` parameter — even `page=1` — is rejected by the API with HTTP 400
  unless at least one filter is present** (live 2027-01-02: `/filings/?page=1`
  → 400, while `/filings/` and `/filings/?page_size=2` → 200). The plugin
  therefore omits `page` for an unfiltered first-page search (newest-posted
  first) and rejects `page > 1` without `query`, `year` or `filing_type`
  locally (`invalid_page`). With any filter, `page=1` is sent normally.
- **`lobby_detail`** normalizes client/registrant names into `client` and
  `registrant` strings (ids alongside), flattens `lobbying_activities` into
  de-duplicated `lobbyists` (given + middle + last + suffix, preserving the
  filing's casing, e.g. `JOHN ROBERTI`) and `issues` (`{code, name,
  description}` from `general_issue_code`, `general_issue_code_display`,
  `description`). `income`/`expenses` are parsed without inventing precision
  (`"100000.00"` → `100000`; null stays null). `url` is `filing_document_url`
  (the official print view) with a fallback to the canonical
  `https://lda.gov/filings/public/filing/<uuid>/print/`; `api_url` is the API
  resource URL. Notes flag null amounts, amendment filings (codes containing
  `A`, including `@` termination amendments) and no-activity filings (codes
  ending in `Y`).
  `foreign_entities`, `affiliated_organizations` and `conviction_disclosures`
  are normalized defensively from the OpenAPI schema fields; they were empty
  arrays in the live probe.
- **`lobby_registrants`** calls `/api/v1/registrants/?registrant_name=&page=&page_size=`
  and returns firm contact details plus the API resource `url`. Clients
  (`/clients/`, whose rows nest the registrant) are not wrapped by a tool;
  `lobby_search` with `match='client'` covers client filings.
- **Errors.** `ToolError.details.reason` is one of `invalid_query`,
  `invalid_match`, `invalid_year`, `invalid_filing_type`, `invalid_limit`,
  `invalid_page`, `invalid_id`, `auth_required`, `invalid_request`,
  `rate_limited`, `not_found`, `http_error`, `network_error`,
  `invalid_response`, `response_too_large`, `invalid_url`, `internal_error`.
  `status` is included when the upstream returned one; `retry_after` (seconds)
  is included on 429 when the `Retry-After` header is present.

## CLI

```
eva lobby status [--json]
eva lobby search [query] [--match any|client|registrant|lobbyist]
                  [--year YYYY] [--filing-type CODE] [--limit N] [--page N] [--json]
eva lobby detail <filing_uuid> [--json]
eva lobby registrants [query] [--limit N] [--page N] [--json]
```

Errors exit 1 with `✗ ...`. The CLI roots `lobby`, `lobby status`,
`lobby search`, `lobby detail`, `lobby registrants` were checked statically on
2027-01-02 against Eva's built-in commands (`hermes_cli`, `cli.py`) and all
eva-market plugin CLI roots (AST scan of `cli_command(...)` calls): no `lobby`
root exists, so no `lobby-desk` fallback alias is needed.

## Endpoints (live-verified 2027-01-02 UTC)

Base: `https://lda.gov/api/v1` — HTTPS GET only. Docs: OpenAPI 3.0.2 at
<https://lda.gov/api/openapi/v1/> (the bare `/api/openapi/v1` path answers 301
to the trailing slash). **`lda.senate.gov` no longer resolves** — its OpenAPI
carried a deprecation notice (2026-01-09) and sunset (2026-07-31) pointing at
`lda.gov` as the successor.

- **Root** — `GET /api/v1/`
  - Live HTTP 200 JSON: `{filings, contributions, registrants, clients,
    lobbyists, constants/filing/filingtypes, constants/filing/lobbyingactivityissues,
    constants/filing/governmententities, constants/general/countries,
    constants/general/states, constants/lobbyist/prefixes, constants/lobbyist/suffixes,
    constants/contribution/itemtypes}`.
- **Filings search** — `GET /api/v1/filings/?filing_year=&client_name=&registrant_name=&lobbyist_name=&filing_type=&page=&page_size=&ordering=-dt_posted`
  - Live `filing_year=2025&page_size=2` → HTTP 200 `{count:109259,
    next:"https://lda.gov/api/v1/filings/?filing_year=2025&page=2&page_size=2",
    previous:null, results:[...]}`. Record keys: `url`, `filing_uuid`,
    `filing_type` (`"RR"`), `filing_type_display` (`"Registration"`),
    `filing_year` (2025), `filing_period` (`"first_quarter"`),
    `filing_period_display` (`"1st Quarter (Jan 1 - Mar 31)"`),
    `filing_document_url` (`https://lda.gov/filings/public/filing/<uuid>/print/`),
    `filing_document_content_type` (`text/html`), `income` (null), `expenses`
    (null), `expenses_method`, `expenses_method_display`, `posted_by_name`
    (`"John Roberti"`), `dt_posted` (`"2025-01-01T12:03:08-05:00"`),
    `termination_date`, registrant address fields, `registrant` `{id, url,
    house_registrant_id, name, description, address..., city, state, zip,
    country, ppb_country, contact_name, contact_telephone, dt_updated}`,
    `client` `{id, url, client_id, name, general_description,
    client_government_entity, client_self_select, state, country, ppb_state,
    ppb_country, effective_date}`, `lobbying_activities` `[{general_issue_code,
    general_issue_code_display, description, foreign_entity_issues,
    lobbyists:[{lobbyist:{id, prefix, first_name, nickname, middle_name,
    last_name, suffix}, covered_position, new}], government_entities:[]}]`,
    `conviction_disclosures`, `foreign_entities`, `affiliated_organizations`.
  - Live filters: `filing_type=Q1` (2025) → count 19,912; `client_name=Google` →
    count 90; `lobbyist_name=Roberti` → count 283; `registrant_name=COVENANT` →
    count 3; `filing_type=ZZ` → **HTTP 400** `{"filing_type":["Select a valid
    choice. ZZ is not one of the available choices."]}`.
  - Live years: `filing_year=2019` → count 80,047; `filing_year=2008` → count
    94,010; `filing_year=2027` → count 0 (year just started).
  - Live ordering: default ascending `dt_posted`; `ordering=-dt_posted` newest
    first.
  - Live paging: `page_size=100` returned 25 rows (cap 25); `page_size=2` with
    `filing_year=2025` returned a `next` link for page 2.
  - Live page rule: `GET /filings/` and `GET /filings/?page_size=2` → HTTP 200
    (count 2,005,868), but `GET /filings/?page=1` with no filter → **HTTP 400**
    `{"detail":"You must pass at least one query string parameter to filter
    the results and be able to paginate the results. …"}`;
    `filings/?filing_year=2025&page=1&page_size=2` → HTTP 200. An explicit
    `page` requires a filter, so the plugin omits `page` for an unfiltered
    first page.
- **Filing detail** — `GET /api/v1/filings/{filing_uuid}/`
  - Live `4f33e46d-4018-4899-8926-c03bb9977ae2` → HTTP 200 with the same 30-key
    Filing object as list rows.
  - Live unknown UUID → **HTTP 404** `{"detail":"No Filing matches the given
    query."}`; malformed UUID → **HTTP 404** `{"detail":"Not found."}` (the API
    uses 404 rather than 400 for bad ids).
  - Live `https://lda.gov/filings/public/filing/4f33e46d-4018-4899-8926-c03bb9977ae2/print/`
    → HTTP 200 `text/html` (official print view).
- **Registrants** — `GET /api/v1/registrants/?registrant_name=&page=&page_size=`
  - Live `registrant_name=Google&page_size=3` → HTTP 200 `{count:1, next:null,
    previous:null, results:[{id:320510, url:"https://lda.gov/api/v1/registrants/320510/",
    house_registrant_id:39479, name:"GOOGLE CLIENT SERVICES LLC",
    description:null, address_1, address_2, city:"Washington", state:"DC",
    zip, country:"US", country_display, ppb_country, contact_name,
    contact_telephone, dt_updated}]}`.
  - Live unfiltered `page_size=2` → count 17,622 (id ascending).
- **Clients / lobbyists** — `GET /api/v1/clients/?client_name=&registrant_name=&page=&page_size=`
  and `/api/v1/lobbyists/?lobbyist_name=` exist and work; live
  `clients/?client_name=Google&page_size=3` → count 71 with nested `registrant`
  `{id, url, name, ...}` per row. Not wrapped by a tool (see behavior notes).
- **Constants** — `GET /api/v1/constants/filing/filingtypes/`
  - Live HTTP 200 array of 50 `{value, name}` pairs (RR…Y@Y), used for local
    filing-type validation and label fallback.
- **Rate limiting**
  - Live burst of ~15 anonymous requests in a minute → **HTTP 429**
    `{"detail":"Request was throttled. Expected available in 8 seconds."}`.
    OpenAPI: anonymous 15/minute (900/hour), API key 120/minute (7,200/hour),
    429 with `Retry-After`; constants are exempt.
  - OpenAPI: Filings/Contributions need at least one query string parameter to
    paginate beyond page 1 (HTTP 400 otherwise); page size defaults to 25;
    auth header is `Authorization: Token <key>`.

Production code uses only the Python standard library (`urllib`) — HTTPS GETs
with a descriptive `User-Agent` (`Eva Lobby Desk/0.1 ... contact@example.invalid`),
per-request timeout (default 15 s, 5–60) and a 4 MiB response cap. The optional
key is redacted from error messages. No telemetry, subprocesses, extra
dependencies or disk writes.

## Caveats

- **Self-reported.** Filings are submitted by lobbyists and registrants under
  the Lobbying Disclosure Act; the Senate OPR publishes but does not verify
  them. Verify the official filing document (`url`) before relying on a figure
  or description.
- **Amendments.** Registrations and reports are frequently amended (`RA`,
  `1A`-`4A`, `MA`, `YA`, termination amendments like `1@`); several filings may
  cover the same registrant/client/period and a later amendment can supersede
  earlier figures. The plugin does not deduplicate or resolve amendments.
- **Amounts.** LD2 reports disclose either income or expenses depending on the
  filer's method (expenses may be adjusted; see `expenses_method`). `null`
  income/expenses means not reported on that filing (e.g. LD1 registrations,
  no-activity `*Y` reports) — never zero. Amounts are reported under LDA
  thresholds and may be rounded or estimated.
- **Coverage.** U.S. federal LDA filings only — not state/local lobbying
  registries, FARA or campaign finance. Filings appear as OPR posts them; 2027
  had no filings on 2027-01-02.
- **Approximate merged totals.** With `match='any'`, `api_counts` are per-field
  and can overlap; `total_results` is `null` by design.
- **Rate limits.** 15/min anonymous; 120/min with a key; `match='any'` spends 3
  requests. `page > 1` needs a filter; `page_size` is capped at 25.
- **Not legal advice.** No compliance or enforcement conclusion; consult counsel
  and verify official records on lda.gov. Usage is subject to the LDA API Terms
  of Service.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`); the shared
`sentinel-bridge/tests/conftest.py` is copied verbatim and
`tests/lobby_desk_test_support.py` maps `lobby-desk` → `eva_lobby_desk_plugin`:

```
cd /srv/eva-agent && PY=/srv/eva-home/installs/c4b83665aad36203/environments/287b8834ab3840bbada057fcf608c3c9/venv/bin/python3.14; timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$PY" python -m pytest /srv/eva-market/plugins/lobby-desk/tests -q
```
