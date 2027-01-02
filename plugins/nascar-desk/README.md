# nascar-desk

Eva plugin `nascar-desk` — keyless NASCAR national series schedules, race results and
driver standings from NASCAR's public cacher JSON on `cf.nascar.com`.
See `plugin.yaml` for the manifest.

## Endpoints (live-verified 2027-01-02)

Series ids: **cup = 1**, **xfinity = 2** (O'Reilly Auto Parts Series, formerly Xfinity),
**trucks = 3**.

| Purpose | Endpoint |
| --- | --- |
| Season schedule | `GET https://cf.nascar.com/cacher/{season}/{series_id}/race_list_basic.json` |
| Race results | `GET https://cf.nascar.com/cacher/{season}/{series_id}/{race_id}/weekend-feed.json` |
| Driver standings | `GET https://cf.nascar.com/cacher/{season}/{series_id}/points-feed.json` |
| Standings fallback | `GET https://cf.nascar.com/cacher/{season}/{series_id}/final/{series_id}-drivers-points.json` |

Live checks on 2027-01-02:

- `2027/1/race_list_basic.json` returned HTTP 200 with 40 races; the first was
  `race_id 5697`, `series_id 1`, **Wheatley Vodka Clash**, Daytona International
  Speedway, `2027-02-13T00:00:00`, FS1/MRN, 70 laps / 175 mi. The 2027 Xfinity (33
  races) and Trucks (25 races) files also returned HTTP 200, as did 2026 (40/33/25)
  and 2025 Cup (41).
- `2026/1/5601/weekend-feed.json` returned HTTP 200 with `weekend_race[0].results`
  (40 rows) for the Cup Championship Race at Homestead-Miami; `5639` (Xfinity) had 38
  results and `5670` (Trucks) 35, both with `inspection_complete: true`. The unrun
  2027 race `5697` returned HTTP 200 with `results: []`.
- `2026/1/points-feed.json` and `2026/1/final/1-drivers-points.json` were identical
  (57 rows, Kyle Larson 2,501 points); 2026 Xfinity/Trucks and 2025 Cup standings were
  also HTTP 200. **Quirk:** `2027/1/points-feed.json` and
  `2027/1/final/1-drivers-points.json` returned the *2026* final payload byte-for-byte
  on 2027-01-02 (not-yet-started season path).

Not available / omitted:

- `.../{race_id}/race_results.json`, `stage_results.json`, `standings.json`,
  `driver_standings.json`, etc. returned HTTP 403 AccessDenied; the weekend feed and
  points files above are the verified paths.
- `https://www.nascar.com/feed/` returned HTTP 403 (Cloudflare challenge), so
  **`nascar_news` is omitted**. No live timing tool is implemented.

## Tools (toolset `nascar-desk`)

- **`nascar_status`** — sources, series ids, endpoints, limits, verification notes,
  caveats and omissions. No network.
- **`nascar_schedule`** — `series` (`cup` default, `xfinity`, `trucks`; aliases `1/2/3`),
  `season` (optional; default current calendar year, falling back to the most recent
  published schedule with a note). Returns `{ok, series, series_label, series_id,
  season, count, races, source, source_url, fetched_at, note?}`; each race is
  `{race_id, name, track?, date_scheduled?, tv?, radio?, laps?, distance?, status?}`
  with `status` = `completed` (schedule row has `inspection_complete`),
  `pending_results` (race date passed, not certified) or `upcoming`.
- **`nascar_race`** — `series`, optional `race_id`, `latest` flag, optional `season`,
  optional `limit` (1–100). With `race_id`, the season is inferred (current year then
  prior years) unless `season` is given; the feed URL is
  `/cacher/{season}/{series_id}/{race_id}/weekend-feed.json`. With `race_id` omitted
  (or `latest=true`), the latest completed race is chosen from the schedule, falling
  back to the previous season before the new season starts (with a note). Returns
  `{ok, series, series_label, series_id, season, race_id, name, track?,
  date_scheduled?, tv?, radio?, laps?, distance?, status, results_provisional,
  winner?, count, total, results, source, source_url, fetched_at, note?}`. Result rows
  are `{finish, driver, number?, team?, manufacturer?, start?, laps_led?, status?,
  points?}` sorted by finish. `status` is `completed`, `provisional` (results present
  but `inspection_complete=false`), `pending_results` or `scheduled`; an unrun race
  returns `results: []` rather than an error.
- **`nascar_standings`** — `series`, optional `season`, `limit` (1–100, default 20).
  Reads `points-feed.json`, falling back to `final/{series_id}-drivers-points.json`.
  Because an unstarted season path serves the previous season's final file, the
  schedule is checked first: an explicit not-yet-started season returns an empty list
  with a note (and does not read the misleading points file); an omitted season falls
  back to the most recent completed season with a note. Returns `{ok, series,
  series_label, series_id, season, kind: "drivers", count, total, standings, source,
  source_url, fetched_at, note?}`; rows are `{position, driver, driver_id?, points?,
  behind_leader?, wins?, top_5?, top_10?, poles?, starts?, laps_led?, dnf?,
  playoff_points?, playoff_rank?}` (`behind_leader` is the absolute value of the
  upstream negative `delta_leader`).

Run data is limited: no live timing, no practices/qualifying, no stage results (the
weekend feed contains `stage_results` / `schedule` but the plugin does not expose
them), no owner standings and no news.

## Settings

| Setting | Default | Range | Purpose |
| --- | --- | --- | --- |
| `request_timeout_seconds` | 20 | 5–120 | Per-request HTTP timeout |

CLI: `eva nascar status | schedule | race | standings` (all support `--json`; errors
print `✗ …` and exit 1). Examples:

```
eva nascar status --json
eva nascar schedule --series cup --season 2027
eva nascar race --race-id 5601 --season 2026 --limit 5 --json
eva nascar race --latest --series cup
eva nascar standings --series cup --season 2026 --limit 10
```

## Caveats and disclosure

- **Unofficial endpoints.** `cf.nascar.com/cacher/...` is undocumented public JSON
  powering NASCAR.com, with no SLA; paths and shapes can change without notice.
  Missing keys return HTTP 403 AccessDenied from the CDN (surfaced as `not_found`
  with `status: 403`).
- **Provisional results.** `weekend-feed.json` results are unofficial until NASCAR
  certifies the race (`inspection_complete`); post-race penalties, disqualifications
  and appeals can change classifications and standings later.
- **Unstarted-season trap.** A season that has not started can serve the prior
  season's final standings file at its path. Do not trust a standings file without the
  schedule guard documented above; always read the `note` when present.
- **Dates.** Schedule timestamps have no timezone suffix; the plugin compares them as
  UTC. Early-season dates can be placeholders (`T00:00:00`) and broadcasters, start
  times and rounds can change.
- **Series naming.** Series 2 is the O'Reilly Auto Parts Series (formerly Xfinity);
  the plugin keeps the key `xfinity` (and series_id 2) for continuity.
- **Omitted tools.** `nascar_news` omitted (HTTP 403 on `www.nascar.com/feed/`); no
  live timing (the live feed path `/cacher/live/series_{id}/{race_id}/live-feed.json`
  exists but is not used).

Read-only HTTPS GETs with stdlib `urllib`, descriptive User-Agent, per-request timeout
and 8 MiB response cap to `cf.nascar.com` only; tool arguments never carry URLs. No
API key, response cache, database, telemetry, subprocesses or disk writes.

## Tests

From the Eva checkout:

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/nascar-desk/tests -q
```
