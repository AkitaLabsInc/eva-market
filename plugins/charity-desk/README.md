# charity-desk

Eva plugin `charity-desk` — keyless US nonprofit lookup through the
[ProPublica Nonprofit Explorer API v2](https://projects.propublica.org/nonprofits/api)
(IRS Exempt Organizations data). Toolset `charity-desk`; CLI
`eva charity status|search|detail`. See `plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `charity_status` | none | `{ok, plugin, version, toolset, keyless, verified_on, source, endpoints, coverage, limits, timeout_seconds, attribution, caveats, notes}`. No network. |
| `charity_search` | `query` (1-200 chars); optional `state` (2-letter USPS code); `page` (zero-indexed, 0-1000, default 0); `limit` (1-25, default 10) | `{ok, query, state, page, limit, count, total_results, num_pages, cur_page, api_per_page, results, notes, attribution, fetched_at}`. Each result: `{ein, name, city, state, ntee_code, url}`. |
| `charity_detail` | `ein` (9 digits, optionally `XX-XXXXXXX`) | `{ok, ein, name, address, city, state, zip, ntee_code, subsection, subsection_code, ruling_date, filings, filing_count, filings_with_figures, filings_pdf_only, url, notes, attribution, fetched_at}`. Each filing: `{year, tax_period, form, pdf_url, revenue, expenses, assets, liabilities}`. |

### Behavior notes

- **Search** sends `q`, `page` (zero-indexed) and, when set, `state[id]=XX` to
  `/api/v2/search.json`. ProPublica returns 25 organizations per page; `limit`
  trims the rows kept from that page (it does not request a smaller page).
  Envelope includes `total_results`, `num_pages`, `cur_page` and `api_per_page`.
  Search hits carry profile data only — **no financial figures**; call
  `charity_detail` with the EIN for filings.
- **Out-of-range pages** return HTTP 404 with a JSON body containing
  `{total_results, organizations: [], num_pages, cur_page, ...}`. The plugin
  recognises that body and returns `count: 0`, `results: []` plus an explicit
  out-of-range note (rather than an error). An ordinary 404 without that body
  stays a `not_found` error.
- **State validation.** Live probing showed an invalid `state[id]=XX` is
  silently ignored by ProPublica (it returns unfiltered results). The plugin
  therefore validates `state` against USPS codes (50 states + DC, PR, VI, GU,
  AS, MP) and fails with `invalid_state` instead of sending a filter that would
  be ignored.
- **EINs.** The API returns EINs as integers with leading zeros trimmed (e.g.
  `142007220`, or `12345` for `000012345`). `charity_search` returns zero-padded
  9-digit strings (`strein` when present, otherwise `zfill(9)`).
  `charity_detail` accepts `142007220` or `14-2007220`, normalizes to 9 digits
  and calls `/api/v2/organizations/{ein}.json`.
- **Unknown EINs.** ProPublica answers an unknown EIN with HTTP 200 and a
  placeholder `organization` `{id: 0, ein: 0, name: "Unknown Organization"}`.
  The plugin maps that placeholder to a `not_found` `ToolError` (no
  `status` key) with a message explaining it.
- **Filings normalization.** `filings_with_data` rows carry financial figures
  (`totrevenue`, `totfuncexpns`, `totassetsend`, `totliabend`) and a numeric
  `formtype`; `filings_without_data` rows are PDF-only (`formtype_str`,
  `pdf_url`, no figures). The plugin merges both, maps `formtype` 0 → `990`,
  1 → `990-EZ`, 2 → `990-PF` (and normalizes `formtype_str` like `990EZ` →
  `990-EZ`), sorts newest first by `tax_prd`, and keeps PDF-only rows with
  `null` figures. Dedupe key is `(tax_period, form)` with the data row winning.
  `filings_with_figures` / `filings_pdf_only` disclose the split; `filing_count`
  is the merged total. There is no separate filings request — live probing
  found `/organizations/{ein}/filings.json` returns HTTP 404.
- **Subsection label.** `subsection` is derived for readability from the IRS
  `subsection_code` (`1`–`29` → `501(c)(n)`, `92` → `4947(a)(1)`); the raw code
  is kept as `subsection_code`.
- **Errors.** `ToolError.details.reason` is one of `invalid_query`,
  `invalid_state`, `invalid_page`, `invalid_limit`, `invalid_ein`, `not_found`,
  `rate_limited`, `http_error`, `network_error`, `invalid_response`,
  `response_too_large`, `invalid_url`, `internal_error`. `status` is included
  when the upstream returned an HTTP status.

## CLI

```
eva charity status [--json]
eva charity search <query> [--state XX] [--page N] [--limit N] [--json]
eva charity detail <ein> [--json]
```

Errors exit 1 with `✗ ...`. The CLI root `charity` was checked statically on 2027-01-02
against Eva's built-in commands and eva-market plugin CLI roots (no `charity` command
exists) and does not conflict; no `eva charity-desk` fallback alias is needed.

## Endpoints (live-verified 2027-01-02 UTC)

Base: `https://projects.propublica.org/nonprofits/api/v2` — keyless, no account,
GET only.

- **Search** — `GET /search.json?q=&page=&state[id]=`
  - Live `q=propublica` returned HTTP 200 `{total_results: 6, organizations:
    [{ein, strein, name, sub_name, city, state, ntee_code, raw_ntee_code,
    subseccd, has_subseccd, have_filings, have_extracts, have_pdfs, score}],
    num_pages: 1, cur_page: 0, page_offset: 0, per_page: 25, search_query:
    "propublica", selected_state: null, selected_ntee: null, selected_code:
    null, data_source: "...", api_version: 2}`.
  - `q=propublica&state[id]=NY` returned HTTP 200 with `total_results: 1` and
    `selected_state: "NY"` (the single hit was EIN 142007220, New York, NY).
  - `q=propublica&page=2` (beyond `num_pages: 1`) returned **HTTP 404** with
    body `{total_results: 6, organizations: [], num_pages: 1, cur_page: 2,
    page_offset: 50, per_page: 25, ...}`.
  - `q=propublica&state[id]=XX` returned **HTTP 200 with all 6 results and
    `selected_state: null`** — invalid states are silently ignored, hence the
    plugin's local validation.
  - Pagination: `page` is zero-indexed; ProPublica reduced search page size from
    100 to 25 on 2023-09-12 and removed v1 on 2023-07-13.
- **Organization** — `GET /organizations/{ein}.json`
  - Live `142007220` returned HTTP 200 `{organization: {...}, filings_with_data:
    [...], filings_without_data: [...], data_source: "...", api_version: 2}`.
  - `organization` keys: `id`, `ein`, `name`, `careofname`, `address`, `city`,
    `state`, `zipcode`, `exemption_number`, `subsection_code` (3), ...,
    `ruling_date` (`2008-02-01`), `asset_amount`, `income_amount`,
    `revenue_amount`, `ntee_code` (`A20`), `created_at`, `updated_at`,
    `data_source`, `have_extracts`, `have_pdfs`, `latest_object_id`.
    `address` was a single street line (`155 AVE AMERICA 13 FL`) with the ZIP in
    `zipcode` (`10013-0000`).
  - `filings_with_data` had 14 rows; each carried `tax_prd`, `tax_prd_yr`,
    `formtype` (0), `pdf_url`, `updated`, `totrevenue`, `totfuncexpns`,
    `totassetsend`, `totliabend`, ... and more form fields. `tax_prd_yr` values
    ran 2011–2024 with `tax_prd` in `YYYYMM` form.
  - `filings_without_data` had 4 rows (2007–2010) with only `tax_prd`,
    `tax_prd_yr`, `formtype`, `formtype_str` (`990`), `pdf_url` — no figures.
  - Unknown EIN `000000000` returned **HTTP 200** with `organization` `{id: 0,
    ein: 0, name: "Unknown Organization", ...}` and placeholder filings
    (including PDF-only rows for 2004–2012); the plugin detects `ein`/`id` 0 and
    returns `not_found`.
  - `GET /organizations/142007220/filings.json` returned **HTTP 404**
    (`Not Found`); filings are embedded in the organization response and the
    plugin never calls a separate filings endpoint.
- **Organization page** — `https://projects.propublica.org/nonprofits/organizations/142007220`
  is the canonical Nonprofit Explorer page URL returned as `url`. On 2027-01-02
  the website page answered **HTTP 403** to `curl` from this host (bot
  protection) while the JSON API answered HTTP 200; the plugin returns the URL
  as a reference and never fetches it.

Production code uses only the Python standard library (`urllib`) — HTTPS GETs
with a descriptive `User-Agent` (`Eva Charity Desk/0.1 ... contact@example.invalid`),
per-request timeout (default 15 s, 5-60) and a 4 MiB response cap. No keys,
telemetry, subprocesses, disk writes or PDF downloads.

## Caveats

- US coverage: organizations in the IRS Exempt Organizations Business Master File
  and IRS Form 990 / 990-EZ / 990-PF filings as compiled by ProPublica. Foreign
  charities, small organizations not required to file, and non-filers may be
  absent; data lags the fiscal year.
- Financial figures are self-reported by the organization on its IRS return and
  are not audited or verified by this plugin. They may be amended, restated,
  misclassified or missing; `null` means no extracted value — never infer or
  invent a figure.
- PDF-only filings have `null` monetary fields; their `pdf_url` is a ProPublica
  download link (rate limited by ProPublica).
- Search is fuzzy and relevance-ranked; confirm identity by EIN, location and
  filings.
- **Not legal, tax, accounting or charity-rating advice.** Deductibility depends
  on the organization's subsection and the donor's circumstances. Verify an EIN
  via the IRS Tax Exempt Organization Search, and review official filings,
  audited financials and state charity registration before donating.
- Usage is subject to ProPublica's Data Terms of Use; ProPublica describes the
  API as a work in progress and subject to change.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/charity-desk/tests -q
```
