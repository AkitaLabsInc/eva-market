# sports-desk

Keyless sports scores, schedules, standings and teams for major leagues through
the `sports-desk` Eva plugin. No API keys, no telemetry, no subprocesses, no disk
writes — just read-only HTTPS GETs to fixed public endpoints from stdlib `urllib`.

## Install

```bash
eva plugins install sports-desk --enable
```

or, in a local checkout:

```bash
eva plugins validate /srv/eva-market/plugins/sports-desk --require-sdk
```

## Tools (toolset `sports`)

| Tool | Arguments | Returns |
| --- | --- | --- |
| `sports_status` | none | `{ok, plugin, keyless, timeout_seconds, supported_leagues, leagues, sources, standings_limit, verified_notes, notes}`. No network call. |
| `sports_scoreboard` | `league` (friendly key), `date` optional `YYYY-MM-DD` (default today, UTC) | `{ok, league, label, date, source, count, games, note}`. Each game: `{league, id, date, status, status_detail, name, home, away, venue?}`; `home`/`away` are `{name, abbr, score}` or null for events without competitors. |
| `sports_standings` | `league`, `limit` optional 1–400 (default 100) | `{ok, league, label, source, season, groups, count, total_rows, truncated, limit, note}`. Group: `{name, abbr, rows}`; row: `{team, abbr, id, stats}` (`stats` maps stat name to display value). |
| `sports_teams` | `league` | `{ok, league, label, source, count, teams, note}`. Team: `{id, name, abbr, location, nickname, slug}` (MLB fallback adds `league`, `division`). |

### League keys

`nfl`, `nba`, `wnba`, `mlb`, `nhl`, `mls`, `epl`, `laliga`, `champions`, `ncaaf`,
`ncaab`, `ufc`, `f1`, `golf`.

Mapping to ESPN paths: `nfl` = football/nfl, `nba` = basketball/nba, `wnba` =
basketball/wnba, `mlb` = baseball/mlb, `nhl` = hockey/nhl, `mls` = soccer/usa.1,
`epl` = soccer/eng.1, `laliga` = soccer/esp.1, `champions` =
soccer/uefa.champions, `ncaaf` = football/college-football, `ncaab` =
basketball/mens-college-basketball, `ufc` = mma/ufc, `f1` = racing/f1, `golf` =
golf/pga.

### Game status and empty results

- `status` is `final`, `live` or `upcoming` for normal games, plus `postponed`,
  `canceled`, `delayed`, `suspended` or `other` when the source says so.
  `status_detail` carries the source's detail string (for example `Final`,
  `75'`, or a scheduled local kickoff time).
- Individual sports (UFC cards, F1 sessions, golf tournaments) do not always
  have head-to-head competitors: `home`/`away` may be null, and `name` carries
  the event title. UFC fighters are mapped from competitors in listing order.
- Off-season or off-day queries are not errors: `games: []` with an explanatory
  `note`. Standings and teams that a league does not publish (for example golf,
  UFC, F1 teams) also return empty lists with a note.
- Standings cap at `limit` rows across groups; `total_rows` and `truncated`
  report what was left out.

## CLI

```bash
eva sports status --json
eva sports scores --league nfl --date 2027-01-02 --json
eva sports scores --league nba --json
eva sports standings --league epl --limit 20 --json
eva sports teams --league mlb --json
```

All subcommands accept `--json`; errors exit 1 and print `✗ …`.

## Sources, verification and caveats

- **ESPN public site API (primary, keyless, unofficial).**
  Scoreboard: `https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/scoreboard?dates=YYYYMMDD`.
  Teams: `https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}/teams`.
  Standings: `https://site.api.espn.com/apis/v2/sports/{sport}/{league}/standings`.
- **Host fallback.** On 2027-01-02 UTC, `site.api.espn.com` answered HTTP 403
  (`Access Denied`) from the build host while `site.web.api.espn.com` answered
  200 for scoreboard, teams and `/apis/v2` standings. The plugin tries
  `site.api.espn.com` first and falls back to `site.web.api.espn.com` on HTTP
  403, 429, 5xx, network errors or invalid responses, noting the fallback in
  `note`.
- **Standings path correction.** `/apis/site/v2/.../standings` returned HTTP 404
  even from a remote fetcher. Live standings are served from
  `/apis/v2/.../standings`.
- **MLB StatsAPI (fallback for MLB, keyless).**
  `https://statsapi.mlb.com/api/v1/schedule?sportId=1&date=YYYY-MM-DD&hydrate=team,linescore`,
  `https://statsapi.mlb.com/api/v1/teams?sportId=1`, and
  `https://statsapi.mlb.com/api/v1/standings?leagueId=103,104&season=YYYY&standingsTypes=regularSeason&hydrate=division`.
  If the current season has no standings yet (off-season), the fallback retries
  the previous season and says so in `note`.
- **NHL API (fallback for NHL, keyless).**
  `https://api-web.nhle.com/v1/scoreboard/YYYY-MM-DD` (filtered to the requested
  date; the API returns a window of dates) and
  `https://api-web.nhle.com/v1/standings/YYYY-MM-DD`. NHL team lists in the
  fallback are derived from that day's standings (32 active teams).
- **Tennis is not exposed in 0.1.0.** The ATP and WTA scoreboards returned 200
  with tournament-grouped events (no home/away game shape) on 2027-01-02; they
  are left out deliberately.
- **Live check notes (2027-01-02 UTC).** Scoreboards returned 200 via
  `site.web.api.espn.com`: nfl 2 events, nba 10, nhl 14, epl 7, laliga 4,
  ncaaf 5, ncaab 17; wnba, mlb, mls, champions, ufc, f1 and golf returned empty
  2027-01-02 scoreboards (off-season or no event that day; MLB on 2026-07-04
  returned 15 games). Teams: nfl 32, nba 30, wnba 15, mlb 30, nhl 32, mls 30,
  epl 20, laliga 20, champions 36, ncaaf 50, ncaab 50, ufc/f1/golf 0. Standings
  returned 200 for every league key: nfl 32 (2 conferences), nba 30 (2), wnba 15
  (2), mlb 30 (2), nhl 32 (2), mls 30 (2), epl 20 (1), laliga 20 (1), champions
  36 (1), ncaaf 124 (8 conferences at default limit 100), ncaab 365 (32
  conferences at default limit 100), f1 36 (25 drivers + 11 constructors) and
  ufc/golf empty (no published standings). Tennis was reachable but excluded.
- **Unofficial API caveat.** ESPN's site API is public but not a documented
  contract: endpoints, hosts and shapes can change without notice. Scores may
  lag the source, and ESPN can rate-limit or block hosts. Treat results as
  informational; no betting, safety or official decisions should rest on them.
- **No keys.** Nothing is read from environment variables or secrets; the only
  setting is `request_timeout_seconds` (default 20, range 5–120).

## Settings (`plugins.entries.sports-desk.settings`)

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `request_timeout_seconds` | int | 20 | Per-request timeout (5–120) for ESPN, MLB StatsAPI and NHL API calls. |

## Tests

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/sports-desk/tests -q
```

Tests are fully offline: a fake fetcher replaces `store.fetch_json` for endpoint
routing and `urllib.request.urlopen` is monkeypatched for `fetch_json` tests.

## Platform notes

Pure Python stdlib (`urllib`, `json`, `datetime`) plus the Eva SDK; no compiled
dependencies, no OS-specific code. Works on Linux, macOS, Windows, FreeBSD,
NetBSD and Adamantium.

Licence: MIT (Akita Labs). Data belongs to its providers (ESPN, MLB Advanced
Media, NHL); no logos or assets are bundled.
