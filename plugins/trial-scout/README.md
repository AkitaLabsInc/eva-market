# trial-scout

Eva plugin `trial-scout` — ClinicalTrials.gov study search and detail using the
public **API v2**, keyless, with **no API key**.

## Install

```bash
eva plugins install trial-scout --enable
# or from a checkout:
eva plugins validate /srv/eva-market/plugins/trial-scout --require-sdk
```

Requires Eva `>=1.1.0`. No Python dependencies beyond the standard library and
`hermes_sdk`; no API key, account or settings are required.

## Tools (toolset `trial-scout`)

| Tool | Arguments | Returns |
|---|---|---|
| `trial_status` | none | `{ok, plugin, version, keyless, sources, limits, settings, timeout_seconds, not_medical_advice, disclaimer, caveats, notes}` — endpoints, limits, timeout, disclaimer; no network |
| `trial_search` | `condition` and/or `term` (at least one), optional `location`, optional `status` (default `RECRUITING`; list or `ALL`), optional `limit` (1–25) | `{ok, condition, location, term, status, limit, count, returned, results, attribution, disclaimer}` |
| `trial_detail` | `nct_id` (`NCT########`) | Normalized study record (below); `ToolError` with `reason: "not_found"` for unknown ids, `"invalid_nct_id"` for malformed ids |

`trial_search` uses the plugin setting `default_search_limit` (default 10) when
`limit` is omitted. `status=ALL` omits the `filter.overallStatus` filter on the
API request; a comma-separated list (e.g. `RECRUITING,NOT_YET_RECRUITING`) is
sent as one `filter.overallStatus` value.

### Normalized search result

```json
{
  "nct_id": "NCT07754461",
  "title": "A Study to Test Whether Survival ...",
  "status": "RECRUITING",
  "phase": "PHASE3",
  "study_type": "INTERVENTIONAL",
  "sponsor": "Boehringer Ingelheim",
  "enrollment": 600,
  "conditions": ["Type 2 Diabetes"],
  "interventions": ["Placebo", "Survodutide"],
  "start_date": "2026-08-24",
  "completion_date": "2028-05-01",
  "primary_completion_date": "2028-01-17",
  "locations_top": [
    {
      "facility": "MD Anderson Cancer Center",
      "city": "Houston",
      "state": "Texas",
      "country": "United States"
    }
  ],
  "locations_count": 153,
  "url": "https://clinicaltrials.gov/study/NCT07754461"
}
```

- Missing scalars are `null`; missing list fields are `[]`.
- `phase` joins the registered phase enums with `, ` (e.g. `PHASE3`, or
  `PHASE1, PHASE2`); it is `null` when the registry has no phase (e.g.
  observational studies).
- `interventions` is a list of names in search results; `trial_detail` returns
  `[{"name": ..., "type": ...}]`.
- `locations_top` is a capped, de-duplicated sample (5 in search, 10 in
  detail); `locations_count` is the number of unique registered locations.
- `url` is the public ClinicalTrials.gov study page.

### Normalized detail record (`trial_detail`)

Common fields: `{nct_id, title, official_title, status, status_verified_date,
phase, study_type, sponsor, collaborators, enrollment, enrollment_type,
conditions, interventions, design: {allocation, intervention_model,
primary_purpose, masking}, start_date, primary_completion_date, completion_date,
first_posted_date, last_update_posted_date, brief_summary,
brief_summary_truncated, brief_summary_chars, eligibility, primary_outcomes,
primary_outcomes_total, primary_outcomes_truncated, locations_top,
locations_count, contacts_top, contacts_count, has_results, source_url,
attribution, disclaimer}`.

`eligibility` is `{sex, minimum_age, maximum_age, healthy_volunteers, std_ages,
criteria, criteria_truncated, criteria_chars}`.

- `brief_summary` is truncated at 1200 characters and `eligibility.criteria` at
  4000 characters. Both carry a `*_truncated` flag and the original character
  count in `*_chars` — check the flags before assuming the text is complete.
- `primary_outcomes` lists up to 5 `{measure, timeframe, description}` entries;
  `primary_outcomes_total` / `primary_outcomes_truncated` disclose the rest.
- `contacts_top` lists up to 3 public `centralContacts` `{name, role, phone,
  email}`; `contacts_count` is the total.
- `has_results` mirrors the API's `hasResults` boolean when present.
- Errors: `ToolError` `reason: "invalid_nct_id"` (bad format — never repaired),
  `"not_found"` (HTTP 404), `"http"`, `"network"`, `"too_large"` or
  `"bad_upstream_response"`.

## CLI

```text
eva trial status [--json]
eva trial search [CONDITION] [--term TEXT] [--location TEXT] [--status STATUS] [--limit N] [--json]
eva trial detail NCT_ID [--json]
```

CLI failures exit `1` with an `✗ …` message; success exits `0`. `eva trial`
prints usage. `--limit` above 25 is clamped to 25 (same as the store).

## Data source and endpoint notes (verified live 2027-01-02)

- **Search**: `GET https://clinicaltrials.gov/api/v2/studies` with
  `query.cond`, `query.locn`, `query.term`, `filter.overallStatus`, `pageSize`,
  `countTotal=true` and `fields=NCTId,BriefTitle,OverallStatus,Phase,
  LeadSponsorName,EnrollmentCount,Condition,InterventionName,StartDate,
  CompletionDate,StudyType,LocationCity,LocationState,LocationCountry,
  LocationFacility,PrimaryCompletionDate`.
  Live response: `{totalCount, studies: [{protocolSection: {...}}],
  nextPageToken?}` — only the requested fields' modules are returned.
- **Detail**: `GET https://clinicaltrials.gov/api/v2/studies/{nctId}` returns
  `{protocolSection, derivedSection?, hasResults?}` with `identificationModule`,
  `statusModule`, `sponsorCollaboratorsModule`, `descriptionModule`,
  `conditionsModule`, `designModule`, `armsInterventionsModule`,
  `outcomesModule`, `eligibilityModule` and `contactsLocationsModule`.
- `filter.overallStatus` accepts comma-separated values from `ACTIVE_NOT_RECRUITING,
  COMPLETED, ENROLLING_BY_INVITATION, NOT_YET_RECRUITING, RECRUITING, SUSPENDED,
  TERMINATED, UNKNOWN, WITHDRAWN, AVAILABLE`. It **rejects `ALL`** (HTTP 400), and
  rejects unknown values (e.g. `ENROLLING`); the plugin validates statuses locally
  and omits the filter for `ALL`.
- Unknown NCT ids answer **HTTP 404** with a plain-text body
  (`NCT number NCT99999999 not found`). Invalid query parameters answer HTTP 400
  with a plain-text message (e.g. unknown `fields` name, unknown parameter);
  `fields` names are validated by the API itself.
- No API key, account, telemetry, subprocesses or local files. Requests are
  HTTPS GET to `clinicaltrials.gov` with User-Agent
  `Eva Trial Scout/0.1 (contact@example.invalid)`, a per-request timeout
  (15 s default) and an 8 MiB response cap. No caching — repeated calls hit the
  live registry.

## Caveats and disclaimer

- ClinicalTrials.gov is a registry of **self-reported** study information
  supplied by sponsors and investigators. Records can lag, be incomplete,
  contain errors, or change at any time.
- **Recruiting status is a registry label**, not a guarantee that a site is
  enrolling or that a trial is accepting new participants. Confirm with the
  study team.
- **Eligibility criteria are summaries** and are often long; only the study
  team can determine eligibility. `eligibility.criteria` may be truncated.
- **Not medical advice.** Do not use this plugin to decide on treatment,
  medication, pregnancy, allergies or any health condition. Consult a qualified
  clinician. Nothing here is a recommendation or endorsement of any study.
- Contact names/phones/emails returned by `trial_detail` are the study's public
  `centralContacts` from the registry; handle them as you would any public
  business contact.
- Search ordering is ClinicalTrials.gov's relevance order. `count` is the
  registry's `totalCount`, not the number of returned `results`.

## Tests

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/trial-scout/tests -q
```

Tests are fully offline: they inject a fake fetcher or monkeypatch
`urllib.request.urlopen` with captured live-shape fixtures.
