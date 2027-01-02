# drought-desk

Eva plugin `drought-desk` — U.S. Drought Monitor (USDM) statistics for states, weekly
history and counties. Keyless, read-only, no API key, no database.

## Install

From Eva Market (when published) or from this checkout:

```bash
eva plugins install drought-desk --enable
# or, from a local clone:
eva plugins validate /path/to/plugins/drought-desk --require-sdk
cp -R plugins/drought-desk "$HERMES_HOME/plugins/drought-desk"
eva plugins enable drought-desk
```

Requires Eva / `hermes_sdk` >= 1.1.0. No Python dependencies beyond the standard
library.

## Tools (toolset `drought-desk`)

| Tool | Arguments | Returns |
|---|---|---|
| `drought_status` | none | `{ok, plugin, version, verified_at, checked_at, coverage, limits, sources, settings, caveats, disclaimers}`. No network. Source status for USDM (verified) and Canada Drought Watch (link-only). |
| `drought_state` | `state` (2-letter code, full name or 2-digit FIPS) | Latest weekly USDM map for a state/DC/PR: `{ok, fetched_at, source, state, state_name, state_fips, date, valid_start, valid_end, categories:{d0,d1,d2,d3,d4}, none_percent, any_drought_percent, severe_plus_percent, dsci, source_url, note}`. |
| `drought_history` | `state`, `weeks` (1–52, default 12) | `{ok, fetched_at, source, state, state_name, state_fips, weeks, count, first_date, last_date, points:[{date, d0, d1, d2, d3, d4, none_percent, dsci}], source_url, note}` oldest → newest. |
| `drought_county` | `county_fips` (5 digits) **or** `state`; optional `county` name substring, `limit` (1–25, default 15) | Single county: `{ok, ..., county_fips, county, state, state_name, date, valid_start, valid_end, categories, none_percent, any_drought_percent, severe_plus_percent, dsci, source_url, note}`. State listing: `{ok, ..., state, state_name, state_fips, date, county_filter, count, total_counties, truncated, counties:[{county_fips, county, state, date, categories, none_percent, any_drought_percent, severe_plus_percent, dsci}], note}` sorted by severity then county name. |

`categories` are USDM **traditional cumulative** percentages of area: `d0` is the
percent of area in D0 or worse (any drought), `d1` is D1 or worse, `d2` is severe or
worse (also exposed as `severe_plus_percent`), `d3` is extreme or worse and `d4` is
exceptional drought only. `any_drought_percent == d0`. `dsci` is the 0–500 Drought
Severity and Coverage Index from USDM's `GetDSCI` endpoint (null with `dsci_error` if
that secondary request fails).

All handlers return a `hermes_sdk.ToolError` (`{message, details:{reason}}`) instead
of raising. Error reasons include `invalid_state`, `invalid_county`, `invalid_query`,
`not_found`, `http`, `network`, `too_large` and `bad_upstream_response`.

## CLI

```bash
eva drought status [--json]
eva drought state CA [--json]
eva drought history California --weeks 12 [--json]
eva drought county 06037 [--json]
eva drought county --state CA --county "Los Angeles" --limit 10 [--json]
```

Errors print `✗ …` and exit 1.

## Data source (live-verified 2027-01-02)

- API base: `https://usdmdataservices.unl.edu/api/` (keyless; send
  `Accept: application/json`; swagger at `/swagger/v1/swagger.json` listed 114 paths
  and `/api/` itself answers 404).
- State: `GET /api/StateStatistics/GetDroughtSeverityStatisticsByAreaPercent?aoi=<2-digit
  state FIPS>&startDate=<M/D/YYYY>&endDate=<M/D/YYYY>&statisticsType=1` → JSON list
  `{mapDate, stateAbbreviation, none, d0..d4, validStart, validEnd, statisticFormatID}`.
  Verified live: `aoi=06` (California) returned mapDate `2026-12-29` with `none=88.15`,
  `d0=11.85`, `d1=2.92`, `d2..d4=0.0`; `aoi=CA` returned `[]` (state aoi is FIPS only).
- County: `GET /api/CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent?aoi=<5-digit
  county FIPS or 2-letter state abbreviation>&...` → JSON list adding `fips`, `county`,
  `state`. Verified live: `aoi=06037` (Los Angeles County) and `aoi=CA` (all California
  counties) both returned rows.
- Index: `GET /api/StateStatistics/GetDSCI` and `GET /api/CountyStatistics/GetDSCI`
  with `aoi`, `StartDate`, `EndDate` → `{name|county/fips/state, mapDate, dsci}`.
  Verified live: California `2026-12-29` `dsci=15`.
- `statisticsType=1` is traditional cumulative; `2` is categorical (each category on
  its own). Dates are documented `M/D/YYYY`; a date range is required (omitting dates
  produced HTTP 500 `SqlDateTime overflow`).
- Coverage: 50 US states, DC and Puerto Rico (FIPS 02..56, 11, 72). AS (60), GU (66),
  MP (69) and VI (78) returned `[]` on the check date.
- Maps are weekly snapshots dated Tuesday and released Thursdays. On 2027-01-02 the
  newest map was dated 2026-12-29 with `validEnd` 2027-01-04.
- `/api/CurrentDroughtConditions/GetCurrentDroughtConditionsByState?stateID=06`
  returned HTTP 404 and is not in the swagger; latest conditions are taken from the
  date-range statistics call instead.
- Canada: Agriculture and Agri-Food Canada Drought Watch
  (`https://agriculture.canada.ca/en/agriculture-and-environment/drought-watch-and-agriweather`)
  is link-only. No keyless API is implemented; DNS resolved on 2027-01-02 but TCP
  connect timed out from this host.

## Settings

Set with `eva config set --force plugins.entries.drought-desk.settings.<key> <value>`.

| Setting | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 20 | Per-request timeout (clamped 1–120 s). |

## Caveats

- USDM categories: D0 Abnormally Dry, D1 Moderate, D2 Severe, D3 Extreme, D4
  Exceptional. Traditional statistics are cumulative (`d0` = D0 or worse, etc.).
- Weekly lag: maps are Tuesday snapshots released Thursday; conditions can change
  between releases.
- Boundary aggregates only, not point measurements or forecasts; local conditions vary
  sharply within a state or county. Use the USDM map for point-level detail.
- Not a drought declaration or emergency; official state, tribal and local
  restrictions and advisories prevail.
- Attribution: the U.S. Drought Monitor is produced by the National Drought Mitigation
  Center (NDMC), USDA and NOAA. Map courtesy of NDMC.

## Disclosure

Read-only HTTPS `GET` requests with a timeout only to the fixed host
`usdmdataservices.unl.edu`; no API keys, credentials, files, cache, database,
telemetry or subprocesses. Tool arguments never contain URLs. The Canada URL in
`drought_status` is informational only and is never fetched.

## Tests

Offline (fake fetcher and monkeypatched `urllib.request.urlopen`; no network):

```bash
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/drought-desk/tests -q
```

## Platform notes

Pure Python standard library (`json`, `urllib`, `datetime`, `re`); no compiled
extensions. Works on NetBSD, FreeBSD, Linux, macOS and Windows wherever Eva runs.
