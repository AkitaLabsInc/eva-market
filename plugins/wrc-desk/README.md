# wrc-desk

Eva plugin `wrc-desk` — keyless World Rally Championship calendar, standings and rally
classifications via the WRC Live Integration widget API on `p-p.redbull.com`.
See `plugin.yaml` for the manifest.

## Endpoint (live-verified 2027-01-02)

Base: `https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api` — the JSON API behind
the official wrc.com results/standings widget (bundle:
`https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/bundle.js`).

| Purpose | Endpoint |
| --- | --- |
| Seasons | `GET /seasons.json` |
| Season calendar | `GET /season-detail.json?seasonId={seasonId}` |
| Championship names | `GET /championship-detail.json?championshipId={id}&seasonId={sid}` |
| Championship standings | `GET /championship-overall-results.json?championshipId={id}&seasonId={sid}` |
| Event + main rally id | `GET /events/{eventId}.json` |
| Rally entry list | `GET /events/{eventId}/rallies/{rallyId}/entries.json` |
| Rally classification | `GET /events/{eventId}/rallies/{rallyId}/results.json` |
| Live event markers | `GET /live-events.json` |

Live checks on 2027-01-02:

- `/seasons.json` returned HTTP 200 with WRC seasons 2018–2027 (2026 = seasonId 47,
  2027 = seasonId 50) plus ERC seasons.
- `/season-detail.json?seasonId=50` returned 15 rounds: Rallye Monte-Carlo (eventId
  698, 2027-01-21 → 2027-01-24, Monaco) through Rally Saudi Arabia (eventId 712,
  2027-11-25 → 2027-11-28), with championships Drivers 374, Co-Drivers 375,
  Constructors 376 and Teams 388. `seasonId=47` (2026) returned 13 completed rounds
  (eventId 635 Rallye Monte Carlo → eventId 647 Rally Italia Sardegna).
- `championship-overall-results.json?championshipId=333&seasonId=47` returned 36
  drivers rows; `championship-detail.json` supplies names (`fieldOne` +
  `fieldTwo`, country `fieldThree`, manufacturer `fieldFour`, team `fieldFive`).
  Top rows: Elfyn EVANS 243, Oliver SOLBERG 238, Sami PAJARI 237. Manufacturers
  championship 335: TOYOTA GAZOO RACING WRT 662, Hyundai 440.
- `championship-overall-results.json?championshipId=374&seasonId=50` (2027 drivers)
  returned `{"championshipId":374,"entryResults":[]}` — no 2027 standings pre-season.
- `/events/635.json` → main `rallyId 703`; `.../703/entries.json` returned 66 entries;
  `.../703/results.json` returned 48 classified rows (`entryId`, `position`,
  `totalTimeMs`, `totalTime`, `diffFirstMs`, `diffFirst`). Leader Oliver SOLBERG
  `PT4H24M59S`, 2nd Elfyn EVANS `PT51.8S` (51.8 s). `/events/698.json` → `rallyId 781`;
  its entries/results returned `[]`. `/live-events.json` returned `[]`.

## Dead / blocked endpoints (do not use)

- **`api.wrc.com` is dead.** The older WRC live timing API from 2021 guides
  (`/contel-page/83388/calendar/active-season/`, `/results-api/rally-event/...`)
  did not resolve on 2027-01-02: `api.wrc.com` CNAMEs to
  `d3lrxhn83kf8hm.cloudfront.net` with no A/AAAA record (DNS "No address associated
  with hostname"). `api.wrc.com/results-api` is unusable.
- **`www.wrc.com` blocks plain clients.** HTML pages and the `/v3/api/graphql/...`
  feed returned HTTP 403 (Akamai) to urllib on 2027-01-02. Because no clean official
  RSS/JSON feed was reachable, **`wrc_news` is omitted**.
- **No live stage timing.** In-stage splits, live stage progress and live overall
  order (Rally.TV/subscription) are not available from the verified keyless API.
  Results here are post-stage/final classifications.

## Tools (toolset `wrc-desk`)

- **`wrc_status`** — source, endpoints, coverage (WRC 2018–2027; latest 2027 = 15
  rounds), kinds, limits, dead endpoints, omissions, verification notes and caveats.
  No network.
- **`wrc_schedule`** — optional `season` (default current calendar year, 2027 on
  2027-01-02). Returns `{ok, season, season_id, name, count, rallies, source,
  source_url, fetched_at}`; each rally is normalized to `{round?, id, name, country?,
  location?, slug?, date_start, date_end, status}` with `status` = `upcoming`,
  `ongoing` or `completed` from date-only event-local dates compared to the UTC date.
- **`wrc_standings`** — `kind` = `drivers` (default) | `co-drivers` |
  `manufacturers` (accepts aliases `codrivers`, `constructors`, `manufacturer`),
  optional `season`, `limit` 1–100 (default 20). Maps the kind to the WRC1
  championship, joins `championship-detail.json` with
  `championship-overall-results.json`, and returns `{ok, season, season_id, kind,
  championship, count, total, standings, source, source_url, fetched_at, note?}`.
  Rows are `{position, name, points?, country?, manufacturer?, team?}`:
  - drivers: `name` = driver (`fieldOne fieldTwo`), `country`, `manufacturer`,
    `team` (`fieldFive`, skipped when "None");
  - co-drivers: `name` is the co-driver's name (no `co_driver` field; `team` is not
    available in this championship entry);
  - manufacturers: `name` = entrant (`fieldOne`), `manufacturer` = make (`fieldTwo`).
  Not-yet-started seasons: an omitted `season` falls back to the previous completed
  season with a note; an explicit `season` returns an empty list with a note (2027
  standings were empty upstream).
- **`wrc_rally`** — `event_id` (from `wrc_schedule`), `name` substring, or neither
  for the latest completed rally; optional `season`, `limit` 1–50 (default 10).
  Resolves the event against the season calendar, then joins `/events/{id}.json`,
  `.../entries.json` and `.../results.json`. Returns `{ok, season, season_id, round?,
  event_id, rally_id, name, country?, location?, date_start?, date_end?, slug?,
  status, results_provisional, count, total, results, source, source_url,
  fetched_at, note?}`. Result rows are `{position, driver, co_driver, entry_id, car?,
  team?, class?, time?, gap?, time_ms?, gap_ms?}`:
  - `time` = `H:MM:SS.mmm` from `totalTimeMs` (e.g. `4:24:59.000`);
  - `gap` = `null` for the leader, `+51.8s` under a minute, `+2:02.200` /
    `+3:07:37.400` above a minute (from `diffFirstMs`);
  - `car` = `manufacturer + vehicleModel`; `class` = group name (e.g. `Rally1`).
  A future rally returns `results: []` with `status: "upcoming"` and a note; an
  ongoing rally sets `results_provisional: true`; a missing classification or entry
  list is tolerated with a note (rows keep `entry_id` and may have null names).
  Name searches check the current calendar year first, then earlier seasons (so
  `name="Sardegna"` resolves to 2026 while `name="Monte"` resolves to the upcoming
  2027 round unless `season=2026` is passed).

## Settings

| Setting | Default | Range | Purpose |
| --- | --- | --- | --- |
| `request_timeout_seconds` | 20 | 5–120 | Per-request HTTP timeout |

CLI: `eva wrc status | schedule | standings | rally` (all support `--json`; errors print
`✗ …` and exit 1). Examples:

```
eva wrc status --json
eva wrc schedule --season 2027
eva wrc standings --kind drivers --season 2026 --limit 10
eva wrc standings --kind manufacturers
eva wrc rally --event-id 635 --season 2026 --limit 5
eva wrc rally --name Sardegna
eva wrc rally --json
```

## Caveats and disclosure

- **Unofficial project endpoints.** `p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api`
  is the widget backend, undocumented and without an SLA; paths, ids and shapes may
  change without notice. `api.wrc.com` from older guides is dead; `www.wrc.com` returns
  HTTP 403 to non-browser clients.
- **Post-stage/final only.** No live stage timing, split times or in-stage order.
  During a rally, classifications reflect the last completed stage and are flagged
  `results_provisional`. Stewards' decisions, penalties and appeals can change results
  and standings later.
- **Season default and off-season.** Default season is the current calendar year.
  Standings for a not-yet-started season are empty upstream; omitted-season standings
  fall back to the previous completed season with a note, explicit seasons return the
  empty list with a note.
- **WRC1 standings only.** WRC2/WRC3/Junior/Masters championships exist upstream but
  are not exposed as `kind`; rally classifications do include a `class` field.
- **Dates.** Schedule dates are date-only, event-local dates compared against the UTC
  date; start times, timezones and stage/shakedown schedules are not returned by these
  endpoints. Calendars can change.
- **Omitted tools.** `wrc_news` (no reachable clean feed; wrc.com 403) and live stage
  timing are omitted.

Read-only HTTPS GETs with stdlib `urllib`, `urlencode`, descriptive User-Agent,
per-request timeout and 8 MiB response cap to `p-p.redbull.com` only; tool arguments
never carry URLs. No API key, response cache (beyond a per-instance memo of seasons
within one call), database, telemetry, subprocesses or disk writes.

## Tests

From the Eva checkout:

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/wrc-desk/tests -q
```
