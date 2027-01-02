# permits-desk

Eva plugin `permits-desk` — keyless municipal building permit search via open city data (Socrata SODA 2.1 JSON): NYC DOB Job Application Filings and Chicago Building Permits. See `plugin.yaml`. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/permits-desk/tests -q`.

## Tools

- `permits_status` — dataset ids, verified live columns, coverage, update lag, limits and caveats (no network).
- `permits_search` — `city` (`nyc` or `chicago`), optional `query` (street/address or applicant/description), optional NYC `borough`, `since_days` (1–365, default 30), `limit` (1–25, default from settings=10).
- `permits_detail` — full normalized record by `city` + `id` (NYC `job__` or `job_s1_no`; Chicago record `id` or `permit_`).
- `permits_recent` — latest permits per city, `limit` 1–25.

## CLI

```text
eva permits status [--json]
eva permits search CITY [QUERY] [--borough NAME] [--since-days N] [--limit N] [--json]
eva permits detail CITY ID [--json]
eva permits recent CITY [--limit N] [--json]
```

CLI failures exit `1` with `✗ …`; success exits `0`. If the `eva permits` root ever clashes with another command, the command group can be exposed as `permits-desk` (no conflict was present in the static CLI inventory when built).

## Live-verified endpoints and columns (2027-01-02)

- **NYC DOB Job Application Filings** — `GET https://data.cityofnewyork.us/resource/ic3t-wcy2.json` (dataset id `ic3t-wcy2`). Real columns include `job_s1_no`, `job__` (9-digit job number), `doc__`, `borough`, `house__`, `street_name`, `zip`, `block`, `lot`, `bin__`, `job_type`, `job_status`, `job_status_descrp`, `pre__filing_date`, `latest_action_date`, `fully_permitted`, `signoff_date`, `initial_cost`, `job_description`, `applicant_s_first_name`, `applicant_s_last_name`, `applicant_professional_title`, `applicant_license__`, `owner_s_business_name`, `gis_latitude`, `gis_longitude`.
  - There is no `pre_filing_date` (one underscore), `zip_code` or `applicant_business_name`: Socrata rejects `pre_filing_date` as `query.soql.no-such-column`.
  - `pre__filing_date` and `latest_action_date` are **text in M/D/YYYY form** with mixed zero-padding (`9/9/2020`, `12/31/2026`), so Socrata ordering/filtering on them is lexicographic, not chronological. `dobrundate` is a load/batch date (most rows shared one date), not a filing date.
  - The plugin builds month `LIKE` patterns (`MM/%/YYYY` and `M/%/YYYY`) covering the requested window, parses dates client-side, filters, deduplicates repeated rows observed for the same `job__`/`doc__`, sorts newest-first and caps to 500 fetched rows. `$q=` full-text and SoQL `upper(...) LIKE` both work with the month clause.
  - ~3.09M rows; dataset excludes jobs submitted through DOB NOW (separate dataset `w9ak-ipjd`). Latest `pre__filing_date` observed: 2026-12-31.
- **Chicago Building Permits** — `GET https://data.cityofchicago.org/resource/ydr8-5enu.json` (dataset id `ydr8-5enu`). Real columns include `id` (record id e.g. `N3013000`), `permit_` (permit number e.g. `B200520841`), `permit_status`, `permit_milestone`, `permit_type`, `application_start_date`, `issue_date`, `street_number`, `street_direction`, `street_name`, `work_type`, `work_description`, `reported_cost`, `community_area`, `ward`, `latitude`, `longitude`, and contact slots `contact_1_type`/`contact_1_name` … `contact_15_type`/`contact_15_name`.
  - There is no `description`, `issued_date`, `estimated_cost` or `contractor_name` column; applicant/owner/contractor are derived from contact slots (e.g. `OWNER`, `WEB APPLICANT`, `GENERAL CONTRACTOR`).
  - `issue_date` is an ISO calendar timestamp; `$order=issue_date DESC` and `issue_date >= 'YYYY-MM-DDT00:00:00.000'` work. Address search works with `upper(street_number || ' ' || street_direction || ' ' || street_name) LIKE`; name/description search uses `$q` (a combined date filter keeps it fast; an unfiltered multi-word `$q` timed out at 60 s).
  - Coverage: permits issued 2006 to present, excluding permits voided/revoked after issuance. Latest `issue_date` observed: 2027-01-01.

## Transport, limits and caveats

- Stdlib `urllib` only: HTTPS to `data.cityofnewyork.us` and `data.cityofchicago.org`; descriptive User-Agent; per-request timeout (default 15 s, 1–120); 8 MiB body cap; gzip handled. No API key, telemetry, subprocesses, extra dependency or local files.
- Limits: 25 results (default 10); `since_days` 1–365 (default 30); query 120 chars; description shortened to 240 chars.
- SoQL literals are single-quote escaped (`'` → `''`); query text rejects `%`, `_`, `\` and control characters so LIKE patterns cannot be broadened by the caller.
- **Public records, not legal advice**: permits and job filings can be amended, superseded or delayed; statuses/milestones/contacts may lag and do not prove work is active, compliant or complete. Not zoning, title, code or legal advice.
- NYC results are a capped sample matched by month and sorted client-side (text date column); unusually busy windows can miss rows. NYC excludes DOB NOW filings; duplicate rows are collapsed.
- Chicago excludes permits voided/revoked after issuance; contact names may reflect the filer rather than the current owner/contractor.
- Addresses are as recorded (no geocoding); coordinates and contacts can be missing.
- Only NYC and Chicago are supported.
