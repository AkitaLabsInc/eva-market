# motogp-desk

Eva plugin `motogp-desk` — keyless MotoGP, Moto2 and Moto3 schedule, results,
classifications, standings and rider directory from the public **Pulselive** JSON
API used by motogp.com. Toolset `motogp`; CLI
`eva motogp status|schedule|results|standings|riders`. See `plugin.yaml` for the
manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `motogp_status` | none | Source, coverage (seasons 1949-2027, classes MotoGP/Moto2/Moto3), observed rate-limit headers, riders-directory and live-timing caveats, verification notes. No network. |
| `motogp_schedule` | `season?` (default current year) | `{season, season_uuid, count, grand_prix_count, test_count, events: [{event_uuid, name, short_name, sponsored_name, circuit, location, country, country_iso, date_start, date_end, status, test}]}`. Test events are included and flagged. |
| `motogp_results` | `event?` (name substring or event_uuid; default latest finished non-test GP), `season?`, `class?` (default MotoGP), `session?` (default `race`) | `{event, sessions: [{session_uuid, type, label, number, date, status}], session, classification: [{position, rider, number, nationality, team, manufacturer, time, gap, best_lap, laps, points, status}], file, note?}`. |
| `motogp_standings` | `season?`, `class?` (default MotoGP) | `{season, class, count, standings: [{position, rider, rider_id, number, nationality, country_iso, team, manufacturer, points, wins, podiums, sprint_wins}], official}`. Empty off-season standings return `count=0` with a note. |
| `motogp_riders` | `season?`, `class?` (default MotoGP) | `{season, class, source, count, riders: [{rider_id, name, first_name, surname, nickname, number, nationality, country_iso, team, manufacturer, class, season, in_grid, current, position?, points?}], note?}`. Uses the riders directory for the current career step and falls back to world standings for other seasons. |

`session` accepts `race`, `sprint`, `qualifying`, `practice`, `warmup` or a
session UUID from the event's `sessions` list. When an event has two sessions of
the same kind (Q1/Q2, Moto2 RAC 1/2), the last one by date/number is chosen.

## CLI

```
eva motogp status [--json]
eva motogp schedule [--season N] [--json]
eva motogp results [event] [--season N] [--class MotoGP|Moto2|Moto3] [--session SESSION] [--json]
eva motogp standings [--season N] [--class MotoGP|Moto2|Moto3] [--json]
eva motogp riders [--season N] [--class MotoGP|Moto2|Moto3] [--json]
```

Errors exit 1 with `✗ ...`.

## Endpoints (live-verified 2027-01-02 UTC)

Base `https://api.motogp.pulselive.com`:

- `GET /motogp/v1/results/seasons` → 79 seasons, 1949-2027, with 2027 flagged
  `current: true`.
- `GET /motogp/v1/results/events?seasonUuid=<uuid>` → 2027: 5 events, all
  `test: true` (Valencia test finished 2026-12-01, four pre-season tests not
  started; **no Grands Prix listed yet**). 2026: 29 events, all `FINISHED`
  (`isFinished=true` returned 29, `isFinished=false` returned `[]`).
- `GET /motogp/v1/results/categories?eventUuid=<uuid>` → MotoGP / Moto2 / Moto3
  (stable UUIDs `e8c110ad-…`, `549640b8-…`, `954f7e65-…`); 2027 test events
  returned `[]`.
- `GET /motogp/v1/results/sessions?eventUuid=<uuid>&categoryUuid=<uuid>` →
  session list (`FP`, `PR`, `Q` with `number` 1/2, `SPR`, `WUP`, `RAC`). Both
  parameters are required (HTTP 400 without them).
- `GET /motogp/v1/results/session/{session_uuid}/classification?test=false|true`
  → `{classification: [...], records, file, files}`. Use `test=true` for test
  events (verified on the 2027 Valencia test). The plural
  `/results/classifications` endpoint does **not** exist (HTTP 400).
- `GET /motogp/v2/results/world-standings?season=<season_uuid>&category=<category_uuid>&type=rider`
  → `{classification: {rider: [...]}, official}`. **The parameter is `season`,
  not `seasonUuid`** — passing `seasonUuid` is silently ignored and returns the
  same table for every season. `season=` returned 33/35/34 riders for 2026
  MotoGP/Moto2/Moto3 (MotoGP leader Marc Marquez, 459 pts) and 29 for 2025.
  2027 returned HTTP 404 `session_not_found` (season not started), reported as
  `count=0` with a note.
- `GET /motogp/v1/riders` → 55 riders (25 MotoGP, 30 Moto2, 0 Moto3 at
  verification), all with `current_career_step.season=2027`. **`seasonUuid` is
  ignored** (identical 80,758-byte response with the 2026 UUID, the 2027 UUID
  and no parameter). For other seasons `motogp_riders` derives the list from
  world standings and says so in `source`/`note`.
- `/motogp/v1/results/standings` is **HTTP 410 Gone** (“Use
  /motogp/v2/results/world-standings”). `/motogp/v1/results/teams` and
  `/motogp/v1/results/riders` do not exist (HTTP 400); `/motogp/v1/results/events/{uuid}`
  does not exist either (HTTP 400).

Observed response headers: `x-ratelimit-limit: 1000, 1000;w=60` (1000 requests
per 60-second window), `x-ratelimit-remaining`, `x-ratelimit-reset`. No API key
was requested or needed for any of these GETs.

Production code uses stdlib `urllib` only: HTTPS GETs with
`User-Agent: EvaMotoGpDesk/0.1 (contact@example.invalid)`, per-request timeout
(default 20 s, 5-120) and a 4 MiB response cap. No keys, telemetry, subprocesses
or disk writes.

## Timing caveats

- **Unofficial endpoint.** Pulselive is the public JSON API behind motogp.com,
  not a documented/supported MotoGP or Dorna contract; it may change, throttle
  or disappear without notice.
- **No live timing.** Live lap timing is a paid MotoGP subscription service and
  is not bypassed; the plugin returns published results, classifications,
  standings and the rider directory only.
- **Provisional results.** Race direction penalties and appeals can change
  classifications and standings after a session; verify consequential results
  against motogp.com.
- **Off-season.** The 2027 calendar listed only pre-season tests on 2027-01-02
  and 2027 world standings returned `session_not_found`; the plugin reports
  empty results with a note instead of inventing rows.
- **Riders directory.** It only holds the current career step; historical
  riders come from standings (no `first_name`/`surname`/team-join metadata for
  riders who have no current step).
- **Session selection.** `race`/`qualifying`/`practice` choose the last matching
  session (Q2 over Q1, Moto2 Race 2 over Race 1); pass an explicit session UUID
  from `sessions` for full control.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/motogp-desk/tests -q
```
