# dining-inspections

Eva plugin `dining-inspections` — restaurant health inspection lookup for New York City and
Chicago from public Socrata open data. Toolset `dining-inspections`:
`dining_status`, `dining_search`, `dining_detail`, `dining_recent`. CLI:
`eva dining status|search|detail|recent`. No API key.

## Install

```
eva plugins install dining-inspections --enable
```

## Sources — verified live 2027-01-02

| City | Dataset | Endpoint | Status |
|---|---|---|---|
| New York City | DOHMH New York City Restaurant Inspection Results (`43nn-pn8j`) | `https://data.cityofnewyork.us/resource/43nn-pn8j.json` | **Verified live** (HTTP 200; latest inspection observed 2026-12-30; a sample row had `record_date` 2027-01-01 for an inspection on 2026-12-30). |
| Chicago | Food Inspections (`4ijn-s7e5`) | `https://data.cityofchicago.org/resource/4ijn-s7e5.json` | **Verified live** (HTTP 200; latest inspection observed 2026-12-31). |

Verified field shapes:

- **NYC**: `camis, dba, boro, building, street, zipcode, cuisine_description, inspection_date,
  action, violation_code, violation_description, critical_flag, score, grade, grade_date,
  record_date, inspection_type` (plus latitude/longitude/location). One row per cited
  violation; an inspection with no violations has a single row with null violation fields.
  `inspection_date` is an ISO timestamp (normalized to `YYYY-MM-DD`). Grade codes: A/B/C
  letter grades, `N` = Not Yet Graded, `Z` = Grade Pending, `P` = Grade Pending issued on
  re-opening after a closure; grade may be null. `critical_flag` is Critical / Not Critical /
  Not Applicable. `upper(building || ' ' || street) LIKE upper('%...%')` and doubled single
  quotes (`''`) were verified working in SoQL.
- **Chicago**: `dba_name, aka_name, license_, facility_type, risk, inspection_date, results,
  violations, latitude, longitude, address, zip, city, state` (plus `inspection_id`,
  `inspection_type`). One row per inspection. `license_` is numeric in Socrata and is the
  establishment id; a few rows have no license. `violations` is a ` | `-separated text blob
  of numbered items (`10. DESCRIPTION - Comments: ...`), with no structured critical flag;
  `PRIORITY VIOLATION`, `PRIORITY FOUNDATION VIOLATION` and `CORE VIOLATION` markers appear
  in some comments. `results` includes Pass, Pass w/ Conditions, Fail, No Entry, Not Ready,
  Out of Business and Business Not Located.
- Both datasets were queried live for name/address search (`upper(dba) LIKE upper('%...%')`
  / `upper(dba_name) ... OR upper(aka_name) ... OR upper(address) ...`), apostrophe escaping,
  `$order=inspection_date DESC`, and equality permalinks (`?camis=...`, `?license_=...`).

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `dining_status` | `probe?: bool = false` | Source details (dataset ids, base/page URLs, fields, verified notes, update-lag notes) and caveats, local only. `probe=true` fetches the latest row from each city and returns `probe: {nyc, chicago}` with `reachable` and `latest_inspection_date` (failures reported, not raised). |
| `dining_search` | `city: nyc\|chicago`, `query: str` (name/address substring, 1-80 chars), `limit?: int = 10` (1-25) | `{ok, city, query, count, matched, limit, truncated, results, source, source_url, fetched_at, notes}`. One normalized summary per matching establishment (latest inspection), ordered by inspection date descending. |
| `dining_detail` | `city: nyc\|chicago`, `id: str` (NYC CAMIS or Chicago license, digits only), `limit?: int = 5` (1-20) | `{ok, city, id, name, address, cuisine/facility_type, latitude, longitude, url, inspections, count, truncated, source, source_url, fetched_at, notes}`. NYC rows are grouped into inspections by date/type/action/score/grade and violations deduplicated; Chicago violations are parsed from the text blob. Violation lists are capped at 50 per inspection (`violations_truncated`). |
| `dining_recent` | `city: nyc\|chicago`, `limit?: int = 10` (1-25) | Same envelope and result shape as `dining_search` without `query`; latest inspection per establishment. |

Normalized result item (search/recent):

```json
{
  "city": "nyc",
  "id": "41514254",
  "name": "ELIM DELI CAFE",
  "address": "851 LEXINGTON AVENUE, Manhattan, NY 10065",
  "cuisine": "Sandwiches",
  "facility_type": null,
  "inspection_date": "2026-12-30",
  "inspection_type": "Cycle Inspection / Re-inspection",
  "result": "Violations were cited in the following area(s).",
  "grade": "Z",
  "score": 31,
  "critical": true,
  "violation_count": 6,
  "latitude": 40.765622651071,
  "longitude": -73.96569031079,
  "url": "https://data.cityofnewyork.us/resource/43nn-pn8j.json?camis=41514254"
}
```

`city` is always first; Chicago items add `aka_name` and `risk`, set `cuisine` to null,
`grade`/`score` to null and put `results` in `result`. `critical` is true when the latest
inspection has a critical violation (NYC `critical_flag` Critical, or Chicago `PRIORITY
VIOLATION`), false when violations are explicitly non-critical, and null when none were
recorded. Missing grades, scores, coordinates, or licenses are null. When the internal
fetch cap is reached, establishments whose latest inspection falls on the oldest fetched
date are marked `partial: true` because their violation counts may be incomplete.

Inspection item in `dining_detail`:

```json
{
  "date": "2026-12-30",
  "type": "Cycle Inspection / Re-inspection",
  "result": "Violations were cited in the following area(s).",
  "grade": "Z",
  "grade_date": "2026-12-30",
  "score": 31,
  "violations": [
    {"code": "04L", "description": "Evidence of mice ...", "critical": true}
  ],
  "violation_count": 6,
  "violations_truncated": false,
  "critical_violations": 3
}
```

Chicago inspections carry `inspection_id`, `result` (from `results`), `grade: null`,
`score: null`, and violations with `classification` (`priority`, `priority_foundation` or
`core`) when a marker is present. `violations_truncated` and `partial` appear when capped.

## CLI

```
eva dining status [--probe] [--json]
eva dining search <city> <query> [--limit N] [--json]
eva dining detail <city> <id> [--limit N] [--json]
eva dining recent <city> [--limit N] [--json]
```

Errors print `✗ <message>` and exit 1. Unknown cities, blank queries and non-numeric ids are
rejected before any request.

## Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| `timeout_seconds` | int | 20 | Per-request timeout for Socrata queries (1-60). Set with `eva config set --force plugins.entries.dining-inspections.settings.timeout_seconds 30`. |

## Behaviour, caveats and disclosure

- **Caveats**: inspection results are historical snapshots of a single visit and are not a
  live food-safety rating or guarantee. Violations may be corrected, re-inspected or
  adjudicated later; grades and scores can change and pending grades are not final outcomes.
  Non-outcome results (No Entry, Not Ready, Out of Business, Business Not Located) are not
  food-safety findings. Chicago has no structured critical flag — severity is inferred from
  violation text and may be missing on older records. Only NYC and Chicago are supported.
- **Update lag**: records appear after the visit (observed: NYC inspection 2026-12-30 with
  `record_date` 2027-01-01; Chicago latest inspection 2026-12-31 on 2027-01-02), and rows
  can be revised later. NYC keeps roughly three years of inspections for active restaurants.
- **Security**: HTTPS only, fixed allowlisted Socrata hosts, redirects refused, 8 MB body cap,
  timeout, descriptive User-Agent. City and sort order are allowlisted (`inspection_date
  DESC`). Search text is escaped for SoQL single-quoted literals (`'` → `''`) and rejects
  control characters and `%`, `_`, `\` wildcards; ids must be digits only.
- **Privacy / side effects**: read-only public data; no API key, credentials, cache, files,
  telemetry or subprocesses. No personal data is collected.
- **Attribution**: NYC data from NYC Open Data (DOHMH), Chicago data from the City of Chicago
  Open Data portal (CDPH). Subject to those portals' terms of use; this plugin is not
  endorsed by either city.

## Tests

Offline only (fake fetcher injected into the store and monkeypatched `urllib_fetch`; no
network):

```
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$PY" python -m pytest /srv/eva-market/plugins/dining-inspections/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `re`); no platform-specific code or extra
dependencies. Runs on NetBSD, FreeBSD, Linux, macOS and Windows wherever Eva runs.
