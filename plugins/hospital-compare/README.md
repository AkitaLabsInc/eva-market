# hospital-compare

Eva plugin `hospital-compare` — hospital quality and waiting-time comparison (toolset `hospital-compare`: `hospital_status`, `hospital_search`, `hospital_detail`, `hospital_waits`) plus the `eva hospital status|search|detail|waits` CLI.

## Sources (verified live 2027-01-02)

| Source | Role | Auth | Notes |
|---|---|---|---|
| **US CMS Provider Data API** — dataset `xubh-q36u` ("Hospital General Information") `https://data.cms.gov/provider-data/api/1/datastore/query/xubh-q36u/0` | Hospital search, ratings, measure-group counts | None (keyless) | 5,435 hospitals observed; metadata modified 2026-10-26, issued 2025-01-08; filters `conditions[i][property|operator|value]` with `=` and `contains` verified |
| **HospitalWaits Public API v1** `https://hospitalwaits.co.uk/api/v1` | NHS England RTT waiting times | None (keyless) | **Third-party** (Doctor Data Ltd, not affiliated with the NHS), built on monthly NHS England RTT statistics; 18 specialties, 574 trusts observed; data through 2026-10-31 |
| **Ontario Health** `https://ontariohealth.ca/system/reporting/performance/time-spent-in-emergency-departments` | Link/notes only | — | Not scraped |
| **CMS Hospital Price Transparency** `https://www.cms.gov/priorities/key-initiatives/hospital-price-transparency` | Link/notes only | — | Per-hospital files are huge; no clean price API — not fetched |

HospitalWaits docs: `https://hospitalwaits.co.uk/api/docs`; OpenAPI: `https://hospitalwaits.co.uk/api/openapi.json`; terms: `https://hospitalwaits.co.uk/terms`. Its envelope is validated on every call (must carry `source` and `publisher`); an unrecognized or unavailable response becomes a `ToolError` (`source_unavailable`).

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `hospital_status` | none (no network) | Sources, dataset vintages, endpoints, limits, settings, disclaimers, notes |
| `hospital_search` | `query?` (name/city contains), `state?` (2 letters), `limit?` (1–25, default 10) | CMS hospital rows; at least one of query/state is required |
| `hospital_detail` | `provider_id` (6-digit CMS `facility_id`, keep leading zeros) | Fuller CMS record with measure-group counts and dataset vintage |
| `hospital_waits` | `trust?`, `query?`, `specialty?`, `limit?` (1–25, default 25) | NHS RTT wait rows (see modes below) |

CMS search rows:

`{provider_id, name, address, city, state, zip, phone, type, ownership, emergency_services, rating, url}`

- `rating` is 1–5 or `null`; `url` points to the Medicare Care Compare hospital page.
- Query mode runs both a `facility_name contains` and a `citytown contains` CMS query (plus `state =` when given) and merges by `provider_id`. `total_matches` is only populated for state-only searches, where CMS reports one count.

CMS detail adds:

`{county, birthing_friendly, rating_footnote, mortality, safety, readmission, patient_experience, timely_and_effective_care, source, source_url, dataset, disclaimer}`

- `mortality` / `safety` / `readmission`: `{group_measure_count, facility_measure_count, better, no_different, worse, footnote}` — these are **counts of CMS quality measures**, not rates.
- `patient_experience` / `timely_and_effective_care`: `{group_measure_count, facility_measure_count, footnote}` (CMS publishes no better/worse split for these groups in this dataset).
- `dataset`: `{id: "xubh-q36u", name, modified: "2026-10-26", issued, verified_on, source_url}`.

NHS waits normalized rows:

`{trust, specialty, wait_weeks, patients_waiting, period, source}`

`hospital_waits` modes:

- `specialty` only → national ranking (`/national/{specialty}?sort=wait`); `period` is the source's `lastUpdated` date because ranking rows omit the RTT period label; `stats` and `methodology_note` are included.
- `trust` + `specialty` → one `/wait` row (trust resolved by slug, name, ODS code, postcode or token match).
- `query` + `specialty` → waits for matching trusts (up to `limit`); per-trust `no_data` is reported in `errors` with `partial: true`.
- `trust` or `query` without `specialty` → trust-directory matches only; wait fields are `null` and a note says no wait data was requested.

Soft-fails (`no_data`, `unknown_trust`, `unknown_specialty`) map to `ToolError` `not_found`; ambiguous names return `ambiguous_trust`/`invalid_specialty` with candidates. A&E and DM01 endpoints exist but are not exposed (A&E is monthly statistics, not live waits).

## CLI

```
eva hospital status [--json]
eva hospital search [QUERY] [--state XX] [--limit N] [--json]
eva hospital detail PROVIDER_ID [--json]
eva hospital waits [--specialty SLUG|NAME] [--trust TRUST] [--query TEXT] [--limit N] [--json]
```

Errors exit 1 with `✗ …`.

## Configuration

| Setting | Default | Notes |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout (1–120) |
| `cache_ttl_seconds` | `300` | In-process cache; `0` disables. NHS specialty/trust directories cache for at least 1 hour when caching is enabled |
| `nhs_enabled` | `true` | When false, `hospital_waits` returns `ToolError` `nhs_disabled` and makes no HospitalWaits requests |

## Data model and failure handling

- Production transport is stdlib `urllib` only: HTTPS GET, per-request timeout, `User-Agent: Eva Hospital Compare/0.1 (contact@example.invalid)`, `urlencode`, gzip handling and a 4 MiB response cap. No keys, telemetry, subprocesses, extra dependencies or local files.
- CMS partial failures during query search (one of the name/city queries fails) set `partial: true` with `errors` and return the surviving rows; if both fail the error is raised as a `ToolError`.
- `hospital_detail` rejects a response whose `facility_id` does not match the requested id (`bad_upstream_response`).
- NHS transport, HTTP, malformed-JSON and envelope failures all surface as `source_unavailable`; the tools never present unverified NHS data.

## Safety and caveats

- **Not medical advice.** In an emergency call **911** (US) or **999** (UK); for urgent NHS advice call **111**.
- CMS Hospital General Information is **historic, self-reported** data (metadata modified 2026-10-26); ratings are not a ranking, and group values are counts of measures, not outcomes or rates.
- NHS waiting times are **third-party monthly RTT statistics** (through October 2026; `lastUpdated` 2026-10-31), not live queue times. Underlying NHS England data is Open Government Licence v3.0; the compilation, rankings and derived figures are © Doctor Data Ltd and are not OGL — include the attribution string when presenting results.
- NHS A&E data is monthly statistics, never live waits.
- Ontario Health and CMS price transparency are link-only; nothing is scraped or downloaded.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/hospital-compare/tests -q
```
