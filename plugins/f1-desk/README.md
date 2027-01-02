# f1-desk

Eva plugin `f1-desk` — keyless Formula 1 schedule, results, qualifying and standings
from **Jolpica F1** (the Ergast-compatible successor) plus **OpenF1** session
listings and session data. Toolset `f1`; CLI
`eva f1 status|schedule|standings|race|drivers|sessions|live`. See `plugin.yaml`
for the manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `f1_status` | none | Sources, current season, rate limits, licensing, timing caveats and live-verification notes. No network. |
| `f1_schedule` | `season?` (default current year) | `{season, count, races: [{season, round, name, date, time, circuit, circuit_id, locality, country, url, has_sprint, sprint_date, sprint_time}]}`. |
| `f1_standings` | `season?`, `kind?` (`drivers`\|`constructors`, default `drivers`) | Driver rows `{position, name, code, number, nationality, team, constructors, points, wins, driver_id}` or constructor rows `{position, name, nationality, points, wins, constructor_id}`. Empty pre-season tables return `count=0` with a note. |
| `f1_race` | `season?`, `round` (1-30) | `{race, results: [{position, driver, code, number, nationality, team, laps, grid, time, status, points, fastest_lap}], qualifying: [{position, driver, code, number, team, q1, q2, q3}]}`. A round with no published results returns a `not_found` tool error. |
| `f1_drivers` | `season?` (default current year) | `{season, count, total, truncated, drivers: [{driver_id, name, given_name, family_name, code, number, nationality, date_of_birth, url, team}]}`. `team` is filled from driver standings when they exist. |
| `f1_session` | `session_key?` (int or `latest`), `year?`, `meeting_key?` (int or `latest`), `limit?` (1-20, default 10) | **List mode** (`session_key` omitted): sessions for the year or meeting, nearest to now first (`selection` is `upcoming`, `recent` or `meeting`), `{total, count, limit, sessions, note?}`. **Data mode** (`session_key` or `meeting_key` supplied): `{session, is_live, is_upcoming, drivers, positions, last_laps, race_control, race_control_total, weather, notes}` — capped to 24 drivers and the last 15 race-control messages. |

`f1_session` is one tool with two modes so the toolset stays at six tools: pass
`session_key` (or only `meeting_key`) for session data; omit both to list sessions.
The CLI exposes the modes separately as `eva f1 sessions` and `eva f1 live`.

## CLI

```
eva f1 status [--json]
eva f1 schedule [--season N] [--json]
eva f1 standings [--season N] [--kind drivers|constructors] [--json]
eva f1 race <round> [--season N] [--json]
eva f1 drivers [--season N] [--json]
eva f1 sessions [--year N] [--meeting-key N] [--limit N] [--json]
eva f1 live [--session-key KEY] [--meeting-key N] [--json]
```

Errors exit 1 with `✗ ...`.

## Endpoints (live-verified 2027-01-02 UTC)

### Jolpica F1 — `https://api.jolpi.ca/ergast/f1/`

- `GET /{season}/races.json` (e.g. `/2027/races.json` → 24 races) — `MRData.RaceTable.Races`.
- `GET /{season}/driverStandings.json`, `GET /{season}/constructorStandings.json` —
  `MRData.StandingsTable.StandingsLists`. The 2027 tables returned `total=0` with
  `StandingsLists: []` (season not started); 2026 returned round 23 standings.
- `GET /{season}/{round}/results.json` → `RaceTable.Races[0].Results`; 2026 round 1
  returned 22 results. `/2027/1/results.json` returned HTTP 200 with
  `Races: []` (no results yet), which the plugin reports as `not_found`.
- `GET /{season}/{round}/qualifying.json` → `QualifyingResults` (`Q1`/`Q2`/`Q3`).
- `GET /{season}/{round}/sprint.json` → `SprintResults`; empty `Races` for non-sprint
  rounds (2026 round 2 returned 2026 sprint results).
- `GET /{season}/drivers.json?limit=100` → `DriverTable.Drivers` (2026: 37 drivers,
  the full season list). All-time `/drivers.json?limit=100` reports `total=886`, so
  the plugin only fetches season-scoped lists. `/constructors.json` also verified.

Rate limits (Jolpica docs): unauthenticated **4 requests/second burst** and
**500 requests/hour sustained**, HTTP 429 when throttled. A descriptive
`User-Agent` is required (`EvaF1Desk/0.1 (contact@example.invalid)`). `limit` max
100, default 30; `offset` paginates. Data is **CC BY-NC-SA 4.0**
(non-commercial); Jolpica is volunteer-run with no uptime or accuracy guarantee.

### OpenF1 — `https://api.openf1.org/v1/`

- `GET /meetings?year=2027` → 25 meetings; `GET /sessions?year=2027` → 124 sessions
  (Practice, Qualifying, Race; 2027-02-24 to 2027-12-12). Keyless.
- `GET /sessions?meeting_key=latest`, `GET /sessions?session_key=latest` — off-season
  `latest` resolved to the 2026 Abu Dhabi race, `session_key=11436`
  (`2026-12-06T13:00:00+00:00`). `GET /meetings?meeting_key=latest` works too.
- For `session_key=11436`: `/drivers` 22 rows; `/position` 605 rows; `/laps` 1,157
  rows (555,492 bytes); `/race_control` 163 rows; `/weather` 151 rows — all 200,
  no key.
- `/car_data?session_key=11436&driver_number=1` returned 33,424 samples
  (5,651,186 bytes, ~3.7 Hz) for a full race; `date>=` filters work (last 40 min
  ≈ 1.5 MB). **`f1_session` intentionally does not fetch car_data** to keep
  payloads bounded.

OpenF1 docs: historical data **from 2023 onwards is free and keyless**; real-time
data (a session in progress or ended less than 30 minutes ago) requires a **paid
OpenF1 subscription**. Free tier limits: **3 requests/second and 30 requests/minute**.
The plugin paces OpenF1 requests at least `openf1_min_interval_seconds` (default
0.35 s) apart within one call so a six-request live call stays under 3 req/s.

## Timing caveats

- Both sources are third-party, unofficial data — **not official FIA/F1 timing or
  classification**. Verify consequential results against formula1.com or the FIA.
- On the free tier, OpenF1 live session requests may fail with HTTP 401/403; the
  plugin returns a `live_restricted` tool error explaining the subscription
  requirement. Historical sessions stay free.
- `latest` off-season is the last completed session (months old); always check
  `session.date_start`, `is_live` and the returned notes.
- Jolpica standings/drivers can be empty before a season starts; the plugin returns
  `count=0` with an explicit note rather than inventing rows.
- Results are provisional until official classification is published; penalties
  and appeals can change them.
- `f1_race` makes up to two Jolpica requests (results, qualifying) and keeps race
  results if qualifying fails; `f1_drivers` makes up to two (drivers, standings for
  team names). `f1_session` data mode makes six OpenF1 requests (session, drivers,
  position, laps, race_control, weather).

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/f1-desk/tests -q
```
