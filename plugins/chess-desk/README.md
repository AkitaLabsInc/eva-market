# chess-desk

Eva plugin `chess-desk` — keyless **Lichess** public API lookups: player profiles
and ratings, leaderboards, and the daily or a specific puzzle. Toolset `chess`;
CLI `eva chess status|profile|top|puzzle`. See `plugin.yaml` for the manifest.

No API key, no account actions, no engine or move analysis. Read-only HTTPS GETs
with stdlib `urllib` only, a descriptive User-Agent, per-request timeout
(`request_timeout_seconds`, default 20, 5-120), 2 MiB response cap, and request
pacing (`min_interval_seconds`, default 1.0, 0-10). No telemetry, subprocesses or
disk writes.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `chess_status` | none (no network) | `{ok, plugin, source, base_url, keyless, coverage, verified_on, timeout_seconds, min_interval_seconds, tools, endpoints, leaderboard_perfs, rate_limits, rate_limit_notes, caveats, verified_notes, no_account_actions, no_engine_analysis}`. |
| `chess_profile` | `username` (2-30 chars: letters, digits, `_`, `-`) | `{username, title?, name?, country?, created_at?, last_seen?, online?, perfs: {bullet?, blitz?, rapid?, classical?, puzzle?, correspondence?}, counts: {games?, rated?, wins?, losses?, draws?, playing?, puzzle?}, url, source, fetched_at, notes?}`. Perf entries hold `{rating?, rd?, progress?, games?, provisional?}`. Makes up to two Lichess requests: `/api/user/{username}` then `/api/users/status?ids={username}`. If the status lookup fails, the profile still returns with `online` omitted and a note. |
| `chess_top` | `perf?` (default `blitz`), `limit?` (1-20, default 10) | `{source, perf, limit, count, players: [{rank, username, title?, rating?, progress?, online?}], fetched_at, note}`. Allowed perfs: `ultraBullet`, `bullet`, `blitz`, `rapid`, `classical`, `chess960`, `crazyhouse`, `antichess`, `atomic`, `horde`, `kingOfTheHill`, `racingKings`, `threeCheck`. Input is case-insensitive (`ultrabullet`, `kingofthehill`). `standard`, `correspondence` and `puzzle` are rejected as `invalid_perf`. |
| `chess_puzzle` | `id?` (omit for the daily puzzle) | `{source: "daily"\|"id", id, rating?, plays?, themes, initial_fen?, initial_ply?, last_move?, solution, moves, solution_first, solution_length, url, game_url?, game?: {id, url, perf?, perf_name?, rated?, clock?, players?: [{name?, id?, title?, rating?, color?}], pgn?}, fetched_at, spoiler_note}`. An unknown id is a `not_found` tool error. |

Notes on the normalized shape:

- `country` is the Lichess `profile.flag` country code (for example `NO`), present
  only when the user publishes a profile flag.
- `name` is `profile.realName` when published. `title` is the FIDE-style Lichess
  title (`GM`, `IM`, …).
- `perfs` progress is Lichess `prog` (rating change over the recent period);
  `provisional` appears when Lichess marks the rating provisional (`prov: true`).
- `counts.puzzle` comes from `perfs.puzzle.games`; `counts.games` is `count.all`.
- `chess_profile` returns `online: true` only when `/api/users/status` includes the
  user with `online: true`; offline users are listed without the flag, so they get
  `online: false`.
- `chess_top` rows have **no country** — the leaderboard endpoint does not return
  one. Ranks follow Lichess order.
- Puzzle `solution` is the full UCI line (`e2f2`, `e3f2`, …); `moves` is the same
  list under the name used in the tool's normalized shape, and `solution_first` is
  the first move. The puzzle is included for convenience — do not spoil it unless
  the user asks for the answer.
- `game_url` is constructed as `https://lichess.org/{game_id}`; `url` is
  `https://lichess.org/training/{puzzle_id}`.

Handlers return `hermes_sdk.ToolError` (never raise) with reasons
`invalid_username`, `invalid_perf`, `invalid_limit`, `invalid_puzzle_id`,
`not_found`, `bad_request`, `rate_limited`, `http_error`, `network_error`,
`response_too_large`, `invalid_response`, `invalid_url` and `internal_error`.

## CLI

```
eva chess status [--json]
eva chess profile <username> [--json]
eva chess top [--perf blitz] [--limit N] [--json]
eva chess puzzle [id] [--json]
```

Errors print `✗ …` and exit 1. `--json` gives machine-readable output.

## Endpoints (live-verified 2027-01-02 UTC)

Base: `https://lichess.org/api`. API reference checked: OpenAPI `2.0.190`
(`https://lichess.org/api` and `/api/openapi.yaml`).

### `GET /api/user/{username}` — 200

Live example `DrNykterstein`: `username` `DrNykterstein`, `title` `GM`,
`createdAt` `1544100290814`, `seenAt` `1798479391880`, `url`
`https://lichess.org/@/DrNykterstein`, `profile` `{}` (account hides profile
details), `count` `{all: 10460, rated: 10445, draw: 834, loss: 2409, win: 7217,
bookmark: 0, playing: 0, import: 0, me: 0}`, and `perfs` with `bullet {games:
9585, rating: 3263, rd: 96, prog: 23}`, `blitz {games: 614, rating: 3196, rd:
156, prog: 66, prov: true}`, `rapid`/`classical`/`correspondence` with 0 games and
provisional defaults, plus variants.

Important shape notes: the counts object is **`count`** (singular) on the live
API, not `counts`; perf progress is **`prog`**, not `progress`; `prov: true`
appears only when provisional; profile fields (`realName`, `flag`, `location`,
`bio`, `fideRating`, …) live under `profile` and may be absent. A missing user
returns HTTP 404 `{"error":"Not found"}`.

### `GET /api/user/{username}/perf/{perf}` — 200 (verified, not a tool endpoint)

`GET /api/user/DrNykterstein/perf/blitz` → `{user: {name}, perf: {glicko: {rating, deviation,
provisional}, nb: 614, progress: 66}, rank, percentile, stat: {highest, lowest,
bestWins, worstLosses, ...}}`. Documented in `chess_status`; the four-tool surface
uses the compact `perfs` block from `/api/user/{username}` instead.

### `GET /api/users/status?ids={username}` — 200

Returns a list with `id`, `name` and optional `title`, `flair`, `patron`; the
`online`, `playing` and `streaming` flags appear **only when true**. Offline users
are returned with only `id` and `name` (or omitted if the id is unknown). The
endpoint is documented as cheap enough to call about every 5 seconds and accepts
up to 100 comma-separated ids.

### `GET /api/player/top/{nb}/{perfType}` — 200

`/api/player/top/5/blitz` returned `{users: [{id, username, perfs: {blitz:
{rating: 2973, progress: 14}}, title: "GM"}, ...]}`. `nb` is 1-100 upstream (the
plugin caps at 20); `perfType` is the enum listed in `chess_status`. **There is no
`/api/top/{perf}` endpoint** — `/api/top/blitz` returned HTTP 404 on 2027-01-02.
Leaderboard rows carry no country/federation. `online: true` appears on some rows.

### `GET /api/puzzle/daily` and `GET /api/puzzle/{id}` — 200

Live daily response (2027-01-02): `{game: {id, perf: {key: "blitz", name:
"Blitz"}, rated: true, players: [{name, id, color, rating}, ...], pgn, clock:
"3+2"}, puzzle: {id: "7xTqf", rating: 1846 (1823 later the same day — puzzle
ratings move as plays accumulate), plays: 118156, solution: ["h6g7",
"g8g7", "d4f5", "g7g8"], themes: ["middlegame", "discoveredCheck", "attraction",
"long", "mateIn3", "sacrifice", "kingsideAttack", "doubleCheck"], fen, lastMove:
"f6g7", initialPly: 37}}`. `/api/puzzle/{id}` returned the same
`{game, puzzle}` shape. An unknown id returned **HTTP 404 with an HTML body** (the
plugin maps it to `not_found`).

### Not exposed

`GET /api/games/user/{username}` (PGN or NDJSON stream) and
`GET /api/user/{username}/perf/{perf}` were reviewed but are not tool endpoints:
games can be enormous and need NDJSON streaming, and the four-tool surface stays
on compact profile/leaderboard/puzzle data. No POST/PUT/DELETE is ever made.

## Rate limits and caveats

- Lichess requires a descriptive `User-Agent`; this plugin sends
  `EvaChessDesk/0.1 (contact@example.invalid)`. Requests missing one may be
  rejected or rate limited.
- Make **one request at a time**. Limits are dynamic; no numeric rate is
  published. On 2027-01-02 these checks received HTTP 429 after roughly a dozen
  requests spaced ~1.2 s apart from the shared host, so treat 429 as normal on
  cloud/shared IPs: wait about a minute, reduce frequency, don't retry in a loop.
  The plugin paces requests inside one call by `min_interval_seconds` (default
  1.0) and never retries automatically. `chess_profile` makes two requests
  (profile + status); `chess_top` and `chess_puzzle` make one.
- Ratings and counts are **as published by Lichess** at request time. Lichess
  ratings are Glicko-2 with `rd` and provisional flags; they are **not official
  FIDE, USCF or over-the-board ratings**.
- A perf with zero games still carries a provisional default rating (for example
  2500 rapid); check `games` / `provisional` before treating a rating as real.
- There is no engine evaluation, move-by-move analysis, game database, opening
  explorer or account action here. `chess_top` has no country column upstream.
- Puzzle `solution` is included; do not reveal it unless asked.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/chess-desk/tests -q
```
