# census-desk

Eva plugin `census-desk` — U.S. Census American Community Survey (ACS) 5-year demographics
from `api.census.gov`. Toolset `census-desk`: `census_status`, `census_indicators`,
`census_profile`. CLI: `eva census status|indicators|profile`.

## Install

```
eva plugins install census-desk --enable
```

## API key requirement

The Census Bureau requires an API key for **all data queries** (in effect since May 2026).
A keyless data request returns HTTP 302 to `https://api.census.gov/data/missing_key.html`
with the header `x-datawebapi-keyerror: 1`; an unregistered key redirects to
`invalid_key.html`. Metadata endpoints (`variables/*.json`, `groups/*.json`,
`examples.json`) remain keyless.

- Free key signup: <https://api.census.gov/data/key_signup.html> (activate via the email link).
- Configure with the plugin setting / secret `census_api_key`, or the `CENSUS_API_KEY`
  environment variable / profile `.env` entry (declared in `optional_env`). Resolution order:
  non-empty `census_api_key` setting → `CENSUS_API_KEY` environment → profile secret.
- The key is sent only to `api.census.gov` as the `key` query parameter. It is never returned
  by `census_status`, never included in `source_url`, and redacted from upstream error text.
- Example: `eva config set --force plugins.entries.census-desk.settings.census_api_key <KEY>`
  or put `CENSUS_API_KEY=<KEY>` in the profile `.env`.

## Sources — verified live 2027-01-02

| Item | Endpoint | Status |
|---|---|---|
| Variable metadata | `GET https://api.census.gov/data/2024/acs/acs5/variables/B01003_001E.json` and group metadata for B01003, B01002, B19013, B25003, B23025, B15003 | **Verified live** (HTTP 200, keyless). Curated codes and labels confirmed for 2024. Metadata for ACS 5-year vintages 2021, 2022, 2023 and 2024 returned HTTP 200; 2025 and 2026 returned HTTP 404. |
| Geography examples | `GET https://api.census.gov/data/2024/acs/acs5/examples.json` | **Verified live.** Confirms `for=state:*`, `for=state:06`, `for=county:*&in=state:06`, `for=place:*&in=state:36` (county and place require the parent state in `in=`). |
| Data query (keyless) | `GET https://api.census.gov/data/2024/acs/acs5?get=NAME,B01003_001E&for=state:*` | **Verified live:** HTTP 302, empty body, `Location: https://api.census.gov/data/missing_key.html`, `x-datawebapi-keyerror: 1`. The API host was also intermittently slow/unresponsive during testing; `census_status(probe=true)` reports current reachability. |
| Data query (with key) | `GET https://api.census.gov/data/{year}/acs/acs5?get=...&for=...&key=...` | **Documented only, not live-verified**: no API key was configured on this host. Response shape (JSON array of arrays, header row first, string values), the 50-variable `get` cap and error shapes follow the Census Data API User Guide. |

## Curated indicators

| Key | Estimate / MOE variables | Description |
|---|---|---|
| `population` | `B01003_001E` / `B01003_001M` | Total population |
| `median_age` | `B01002_001E` / `B01002_001M` | Median age (years) |
| `median_household_income` | `B19013_001E` / `B19013_001M` | Median household income, past 12 months, inflation-adjusted (USD) |
| `households` | `B25003_001E` / `B25003_001M` | Occupied housing units (households) |
| `owner_occupied` | `B25003_002E` / `B25003_002M` | Owner-occupied households |
| `renter_occupied` | `B25003_003E` / `B25003_003M` | Renter-occupied households |
| `labor_force` | `B23025_003E` / `B23025_003M` | Civilian labor force |
| `unemployed` | `B23025_005E` / `B23025_005M` | Unemployed (civilian labor force) |
| `adults_25_plus` | `B15003_001E` / `B15003_001M` | Population 25 years and over |

Derived locally (each entry has `derived: true`, `moe: null` unless noted):

| Key | Formula |
|---|---|
| `bachelors_or_higher` | Sum of `B15003_022E`..`B15003_025E` (bachelor's, master's, professional, doctorate); MOE is the root-sum-square of the four component MOEs (approximate). If any component estimate is missing the sum is null. |
| `pct_bachelors_or_higher` | `bachelors_or_higher / adults_25_plus * 100`, rounded to 1 decimal |
| `owner_occupied_pct` | `owner_occupied / households * 100`, rounded to 1 decimal |
| `renter_occupied_pct` | `renter_occupied / households * 100`, rounded to 1 decimal |
| `unemployment_rate` | `unemployed / labor_force * 100`, rounded to 1 decimal |

`census_profile` requests 27 variables (NAME + 13 estimate/MOE pairs + 4 education components
with MOEs), well under the API's 50-variable `get` limit.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `census_status` | `probe?: bool = false` | Local: base URL, dataset `acs/acs5`, latest verified year (2024), available years (2021-2024), key required flag, whether a key is configured and its source (never the key), limits and ACS caveats. `probe=true` checks the keyless variable-metadata endpoint and, when a key is configured, one state data query; results appear under `probe` without raising. Without a key the data probe reports `reason: key_required`. |
| `census_indicators` | none | Static curated variable list `{ok, dataset, year_default, available_years, count, derived_count, variables, education_components, derived, caveats, source, notes}`. No network, no key. |
| `census_profile` | `level?: state\|county\|place = state`, `state?`, `county?`, `place?`, `year?: 2021-2024`, `limit?: 1-100` | `{ok, level, year, dataset, dataset_title, period, geography, count, matched, limit, truncated, rows, source, source_url, fetched_at, notes}`. Each row is `{name, level, state, county?, place?, variables}` with `variables[key] = {value, moe}` (+ `note` on suppressed/controlled values; derived entries add `derived: true`). |

Geography rules:

- `level=state`: `state` accepts a 2-letter abbreviation (`CA`) or 2-digit FIPS (`06`); omit it
  (or `all`/`*`) for all states. Default `limit` 60.
- `level=county`: `state` is required; `county` is a 1-3 digit FIPS code (zero-padded, e.g.
  `61` → `061`), or omit it for all counties in the state (`for=county:*&in=state:XX`).
- `level=place`: `state` is required; `place` is a 1-5 digit FIPS code (zero-padded, e.g.
  `51000` for New York city), or omit it for all places in the state.
- Default `limit` is 25 for county/place calls, max 100. `matched` is the total row count
  returned by the API before slicing; `truncated` is true when `matched > limit`.
- Unknown or missing geographies (HTTP 204 / empty rows) return a `not_found` tool error.

## CLI

```
eva census status [--probe] [--json]
eva census indicators [--json]
eva census profile [--level state|county|place] [--state XX] [--county FFF]
                    [--place PPPPP] [--year YYYY] [--limit N] [--json]
```

Errors print `✗ <message>` and exit 1.

## Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| `census_api_key` | secret (`env: CENSUS_API_KEY`) | `""` | Census Data API key; required for data queries (`census_profile`). Stored in the profile `.env` as `CENSUS_API_KEY` unless set inline; never echoed or logged. |
| `timeout_seconds` | int | 20 | Per-request timeout (1-60). |

## Caveats and disclosure

- **ACS 5-year estimates are survey estimates, not counts.** They pool five calendar years
  (e.g. 2020-2024 for the 2024 vintage) and carry sampling error; margins of error are at 90%
  confidence and should be read alongside each estimate.
- **Census special value codes** are translated: estimates such as `-666666666` (not computed,
  insufficient sample observations), `-999999999` and `-888888888` become `value: null` with a
  `note`; MOE codes `-222222222` / `-333333333` / `-999999999` become `moe: null` with a note;
  `-555555555` (estimate controlled) is treated as `moe: 0` with a note.
- **Geography vintage**: boundaries, places and counties follow the selected ACS vintage year
  and may change between vintages.
- **Not endorsed**: data are from the U.S. Census Bureau Data API, but this product is not
  endorsed or certified by the Census Bureau.
- **Security**: HTTPS only, fixed base `https://api.census.gov/data`, redirects refused
  (so key-error 302s are detected, not followed), 8 MB body cap, timeout, descriptive
  User-Agent. Inputs are validated (state allowlist, FIPS digit ranges, vintage allowlist,
  level allowlist, row caps). The API key is only sent to `api.census.gov`.
- **Privacy / side effects**: read-only public data; no cache, files, telemetry or
  subprocesses. No personal data is collected.

## Tests

Offline only (fake fetcher injected into the store and monkeypatched `urllib_fetch`; no
network):

```
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$PY" python -m pytest /srv/eva-market/plugins/census-desk/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `math`, `re`); no platform-specific code or
extra dependencies. Runs on NetBSD, FreeBSD, Linux, macOS and Windows wherever Eva runs.
