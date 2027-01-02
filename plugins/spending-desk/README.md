# spending-desk

Eva plugin `spending-desk` — keyless US federal spending transparency through the
[USAspending API v2](https://api.usaspending.gov/docs/intro-tutorial) (U.S. Department of
the Treasury). Toolset `spending-desk`; CLI `eva spending status|search|by-agency|detail`.
See `plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `spending_status` | none | `{ok, plugin, version, toolset, keyless, verified_on, source, endpoints, award_type_codes, coverage, limits, timeout_seconds, attribution, caveats, notes}`. No network. |
| `spending_search` | optional `query`, `recipient`, `agency`; `award_type` (`contracts` \| `grants` \| `both`, default `contracts`); optional `state` (2-letter); optional `start_date`/`end_date` (`YYYY-MM-DD`, default last 90 days); `limit` (1-25, default 10) | `{ok, query, recipient, agency, award_type, state, start_date, end_date, limit, count, has_next, results, notes, api_messages, attribution, fetched_at}`. Each result: `{award_id, detail_id, recipient, amount, agency, sub_agency, description_short, start_date, end_date, url}`. |
| `spending_by_agency` | `award_type` (`contracts` \| `grants` \| `both`, default `contracts`); optional `start_date`/`end_date`; `limit` (1-15, default 10) | `{ok, award_type, start_date, end_date, limit, count, has_next, spending_level, results, notes, api_messages, attribution, fetched_at}`. Each result: `{agency, code, amount}`. |
| `spending_detail` | `award_id` (generated `detail_id` from search, or a plain Award ID such as `HT940216C0001` / `NY-2024-057`) | `{award_id, detail_id, category, recipient, recipient_uei, amount, agency, sub_agency, description, dates, place, naics, psc, cfda, resolved_via, url, attribution, fetched_at}`. |

### Behavior notes

- **Amounts are obligations, not outlays.** `Award Amount` from search and
  `total_obligation` from detail are money committed/awarded, not money paid out. Data is
  agency-reported through FPDS (contracts) and federal assistance systems (FAADS/grants),
  lags real-world signing/modification and can be revised.
- **Prime awards only.** `spending_search` uses `spending_level: "awards"`; subawards are
  not included. `spending_by_agency` uses the category endpoint, which reports
  `spending_level: "transactions"` — obligations summed by awarding agency, **without** an
  award count or outlay figures.
- **Award type codes cannot be mixed in one request.** USAspending returns HTTP 422
  ("award_type_codes must only contain types from one group") when contract (`A`,`B`,`C`,`D`)
  and grant (`02`,`03`,`04`,`05`) codes are combined. `award_type: "both"` therefore issues
  two requests and merges: search rows are sorted by amount descending and trimmed to
  `limit` (setting `has_next` when trimmed); agency rows are summed per agency (each
  request asks for up to the API maximum of 100 agencies so an agency ranked below the
  plugin limit within either group is not lost), sorted descending and trimmed. The
  validated code groups are listed in `spending_status`.
- **Dates.** Both dates are optional: `end_date` defaults to today (UTC) and `start_date`
  to 90 days before it (inclusive window of 90 days). `YYYY-MM-DD` is required; dates must
  be valid, `start_date <= end_date`, and on/after **2007-10-01** (the earliest date the
  API's award search accepts, per its own `messages`). Future end dates are passed through.
- **Filters.** `query` → `keywords: [query]`; `recipient` → `recipient_search_text:
  [recipient]`; `agency` → `agencies: [{type: "awarding", tier: "toptier", name: agency}]`
  (must match the toptier awarding agency name USAspending uses, e.g. `Department of
  Defense` — partial names may return zero rows); `state` → `place_of_performance_locations:
  [{country: "USA", state: "NY"}]`. `state` is validated against USPS state/territory codes
  (50 states + DC, PR, VI, GU, AS, MP). All filters are optional: with none, the tool
  returns the highest-amount awards in the period and says so in `notes`.
- **No total match count.** `spending_by_award` returns `page_metadata.hasNext` but no total;
  `count` is the number of normalized rows returned. Zero matches return `count: 0`,
  `results: []` and an explicit note (never an error).
- **Accountability of IDs.** Search results carry `award_id` (human Award ID, i.e. PIID/FAIN)
  and `detail_id` (`generated_internal_id`, e.g. `CONT_AWD_…` or `ASST_NON_…`).
  `spending_detail` accepts either: plain Award IDs are resolved with an `award_ids` filter
  search over contracts then grants before the detail GET (the filter is case-sensitive, so
  a lowercase plain id is retried uppercased after the exact attempt); generated ids go
  straight to the detail endpoint. `url` is `https://www.usaspending.gov/award/{detail_id}`.
- **Errors.** `ToolError.details.reason` is one of `invalid_query`, `invalid_recipient`,
  `invalid_agency`, `invalid_award_type`, `invalid_limit`, `invalid_state`, `invalid_date`,
  `invalid_date_range`, `invalid_award_id`, `not_found`, `rate_limited`, `http_error`,
  `network_error`, `invalid_response`, `response_too_large`, `invalid_url`, `internal_error`.
  `status` is included when the upstream returned an HTTP status.
- **Detail normalization.** `naics`/`psc` are `{code, description}` taken from
  `naics_hierarchy.base_code` / `psc_hierarchy.base_code`, falling back to
  `latest_transaction_contract_data.naics` / `product_or_service_code` (grants have neither
  and return `null`). `place` is `{city, state, state_code, country}`; `dates` is
  `{start_date, end_date, last_modified_date}`; `cfda` is `{number, title}` for grants when
  `cfda_info` is present; `resolved_via` is `direct` or `award_ids_search`.

## CLI

```
eva spending status [--json]
eva spending search [--query TEXT] [--recipient TEXT] [--agency NAME]
                    [--award-type contracts|grants|both] [--state XX]
                    [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]
                    [--limit N] [--json]
eva spending by-agency [--award-type contracts|grants|both]
                        [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]
                        [--limit N] [--json]
eva spending detail <award_id> [--json]
```

Errors exit 1 with `✗ ...`. The CLI root `spending` was checked statically on 2027-01-02
against Eva's built-in commands and eva-market plugin CLI roots (no `spending` command
exists) and does not conflict; no `eva spending-desk` fallback alias is needed.

## Endpoints (live-verified 2027-01-02 UTC)

Base: `https://api.usaspending.gov/api/v2` — keyless, no account.

- **Award search** — `POST /api/v2/search/spending_by_award/`
  - Body: `{fields: [...], filters: {award_type_codes: [...], time_period: [{start_date,
    end_date}], keywords?, recipient_search_text?, agencies?, place_of_performance_locations?},
    page: 1, limit, sort: "Award Amount", order: "desc"}`.
  - Live response (HTTP 200): `{spending_level: "awards", limit, results: [...],
    page_metadata: {page, hasNext, last_record_unique_id, last_record_sort_value},
    messages: [...]}`. With the fields `Award ID`, `Recipient Name`, `Award Amount`,
    `Awarding Agency`, `Awarding Sub Agency`, `Start Date`, `End Date`, `Description`,
    `recipient_id`, `award_id`, each row came back with those keys plus `internal_id`,
    `awarding_agency_id`, `agency_slug` and `generated_internal_id`; the requested
    `award_id` field was `null`. `Award Amount` is a number; dates are `YYYY-MM-DD`.
  - Verified filters: `keywords: ["lockheed"]`; `recipient_search_text: ["humana"]`;
    `agencies: [{type: "awarding", tier: "toptier", name: "Department of Defense"}]`;
    `place_of_performance_locations: [{country: "USA", state: "NY"}]` (grants) and
    `state: "TX"` (contracts) — all returned filtered HTTP 200 results.
  - `award_type_codes: ["A","B","C","D"]` and `["02","03","04","05"]` both work.
    **Mixing them in one request returned HTTP 422** `{"message": "'award_type_codes'
    must only contain types from one group.", "award_type_groups": {...}}`; the plugin
    splits `both` into two requests.
  - `award_ids: ["HT940216C0001"]` (contracts) and `award_ids: ["NY-2024-057"]` (grants,
    with codes `02-05`) each returned the matching single award with its
    `generated_internal_id`; unknown ids return `results: []` HTTP 200.
  - `messages` states: search start dates are limited to an earliest date of `2007-10-01`.
  - No total count field is returned.
- **Agency totals** — `POST /api/v2/search/spending_by_category/awarding_agency/`
  - The category is **in the path**. Live response (HTTP 200): `{category:
    "awarding_agency", spending_level: "transactions", limit, page_metadata: {...},
    results: [{id, code, name, agency_slug, amount, total_outlays}], messages: [...]}`,
    ordered by amount descending; `total_outlays` was `null`.
  - **Body-only `POST /api/v2/search/spending_by_category/` with `{category:
    "awarding_agency"}` returned HTTP 404**, so the plugin uses the path form.
  - No award count is returned by this endpoint.
- **Reference agency** — `GET /api/v2/reference/agency/?page=1` (and without query)
  **returned HTTP 404**; `GET /api/v2/references/agency/456/` returned HTTP 200
  `{results: {agency_name: "Department of the Treasury", ...}}`. No agency-list endpoint is
  used by the plugin; agency totals come from the category endpoint above.
- **Award detail** — `GET /api/v2/awards/{generated_unique_award_id}/`
  - Live HTTP 200 for `CONT_AWD_HT940216C0001_9700_-NONE-_-NONE-` (contract) and
    `ASST_NON_NY-2024-057_069` (grant). Keys include `id`,
    `generated_unique_award_id`, `piid` (contract) or `fain`/`uri` (grant), `category`
    (`contract`/`grant`), `type`, `type_description`, `description`, `total_obligation`,
    `date_signed`, `period_of_performance: {start_date, end_date, last_modified_date,
    potential_end_date?}`, `place_of_performance: {city_name, state_code, state_name,
    country_name, zip5, ...}`, `awarding_agency: {id, toptier_agency: {name, code,
    abbreviation, slug}, subtier_agency: {name, code, abbreviation}, office_agency_name}`,
    `recipient: {recipient_name, recipient_uei, recipient_unique_id, ...}`,
    `naics_hierarchy`, `psc_hierarchy` (contracts) and `cfda_info` (grants; list with
    `cfda_number`, `cfda_title`, …), `latest_transaction_contract_data` (contracts; carries
    `naics`, `naics_description`, `product_or_service_code`,
    `product_or_service_description`).
  - A missing generated id returned **HTTP 404 JSON** `{"detail": "No Award found with:
    {'generated_unique_award_id_legacy': 'CONT_AWD_NOPE_9700_-NONE-_-NONE-'}"}`.
  - A **plain Award ID** path (`/api/v2/awards/HT940216C0001/`) returned **HTML 404**;
    `/api/v2/awards/ASST_NON_NY-2024-057_069` (no trailing slash) answered HTTP 301 to the
    trailing-slash URL, so the plugin always adds the slash.
- **Award page URL** — `https://www.usaspending.gov/award/{generated_unique_award_id}`
  returned HTTP 200 (HTML SPA shell; the plugin links to it and never fetches it).

Production code uses only the Python standard library (`urllib`) — HTTPS requests with a
descriptive `User-Agent` (`Eva Spending Desk/0.1 ... contact@example.invalid`), per-request
timeout (default 20 s, 5-60) and a 4 MiB response cap. POST requests send JSON bodies
(`Content-Type: application/json`); detail uses GET. No keys, telemetry, subprocesses, disk
writes or subaward queries.

## Caveats

- Obligations ≠ outlays ≠ annual budget authority; totals can shift as awards are modified
  or de-obligated.
- Prime awards only; subawards are excluded.
- Data is reported by agencies (FPDS for contracts; FAADS/grants systems for assistance)
  and updates on a lag; recent weeks may be incomplete.
- Agency names must be the toptier awarding agency name as USAspending displays it.
- The API returns `spending_by_award` matches without a grand total; `has_next` only says
  more rows exist.
- The data records obligations as reported; the plugin draws no political conclusion and
  does not infer waste, fraud or intent.
- `spending_detail` resolves plain Award IDs via an extra search request (contracts first,
  then grants) and requires an exact `Award ID` match; if neither group returns it, the
  result is `not_found`.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/spending-desk/tests -q
```
