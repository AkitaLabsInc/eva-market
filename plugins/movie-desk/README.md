# movie-desk

Eva plugin `movie-desk` — movie and TV metadata from the **TMDB v3 API**, plus optional
**OMDb** ratings. Five tools (toolset `movie-desk`: `movie_status`, `movie_search`,
`movie_detail`, `movie_trending`, `movie_ratings`) and
`eva movie status|search|detail|trending|ratings`.

Tests: `cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/movie-desk/tests -q`.

## API keys and live verification (2027-01-02)

**TMDB key is required for search/detail/trending; an OMDb key is required only for
ratings.** Verified live from this host on 2027-01-02:

- TMDB `GET https://api.themoviedb.org/3/search/movie?query=Inception` with no key,
  empty `api_key=`, or an invalid `api_key` returned **HTTP 401**:
  `{"status_code":7,"status_message":"Invalid API key: You must be granted a valid key.","success":false}`.
  `GET /search/tv`, `GET /movie/550?append_to_response=credits,external_ids,recommendations`,
  `GET /tv/123?append_to_response=credits,external_ids,recommendations`,
  `GET /trending/movie/week` and `GET /trending/all/day` likewise returned **HTTP 401**
  without a key. `GET /3` itself answered HTTP 204.
- OMDb `GET https://www.omdbapi.com/?t=Inception&plot=short` with no key, empty
  `apikey=`, or an invalid `apikey` returned **HTTP 401**:
  `{"Response":"False","Error":"No API key provided."}` (invalid key was also 401).
- Documentation fetched 2027-01-02:
  - TMDB reference pages (`developer.themoviedb.org/reference/search-movie`,
    `search-tv`, `movie-details`, `tv-series-details`, `trending-movies`,
    `trending-tv`, `trending-all`) confirm v3 endpoints, `query`/`year` on
    `/search/movie`, `query`/`year`/`first_air_date_year` on `/search/tv`,
    `append_to_response` (comma-separated, up to 20 items) on `/movie/{id}` and
    `/tv/{id}`, and `/trending/{media_type}/{time_window}` where `media_type` is
    `movie`/`tv`/`all` and `time_window` is `day`/`week`. The trending `all` docs
    note that it returns movies, TV shows and people; this plugin skips people.
  - TMDB authentication docs confirm v3 accepts either the `api_key` query parameter
    or an `Authorization: Bearer` access token; this plugin uses `api_key`.
  - OMDb docs (`https://www.omdbapi.com/`) confirm `apikey`, `t` (title), `i` (IMDb
    id), `y` (year), `plot=short`, `r=json`, and that at least one of `i`/`t` is
    required for a title/id lookup. The changelog notes support for 8-digit IMDb ids
    (so both `tt1234567` and `tt12345678` are accepted).
- **Not live-verified:** authenticated HTTP 200 responses (no key was available in
  this environment). Normalization follows the published API schemas and handles
  missing fields defensively.
- Free keys: TMDB <https://www.themoviedb.org/settings/api>; OMDb
  <https://www.omdbapi.com/apikey.aspx>.

Keys are read from the `tmdb_api_key` / `omdb_api_key` plugin settings or the
`TMDB_API_KEY` / `OMDB_API_KEY` environment variables (a non-empty setting wins).
Each key is sent only as a query parameter (`api_key` to `api.themoviedb.org`,
`apikey` to `www.omdbapi.com`) over HTTPS and is redacted from every error message;
results, status output and the CLI never echo it.

## Tools

All tools return `hermes_sdk.ToolError` (never raise) with `details.reason` in
`missing_api_key`, `invalid_arguments`, `not_found`, `http`, `network`, `too_large`,
`bad_upstream_response` or `error` (`http` errors also carry `details.status`).

- **`movie_status`** — no network. Returns `{ok, plugin, version, toolset, tools,
  tmdb_configured, tmdb_key_source, omdb_configured, omdb_key_source, providers,
  endpoints, settings, timeout_seconds, limits, attribution, omdb_attribution,
  terms_urls, notes}`. `tmdb_configured` / `omdb_configured` reflect setting or env
  presence; key values are never returned.
- **`movie_search`** — args: `query` (required, ≤200 chars), `year?` (1870–2100),
  `media` (`movie` default | `tv`), `limit` (1–20, default 10). Calls
  `GET https://api.themoviedb.org/3/search/movie` or `/search/tv` with `query`,
  `include_adult=false`, `page=1` and the year filter (`year` for movies;
  `first_air_date_year` for TV). TMDB returns 20 items per page; `limit` slices that
  first page. Returns `{ok, source, media_type, query, count, returned_by_api,
  total_results, skipped, results, fetched_at, attribution, terms_url, note}`. Each
  result is normalized to `{tmdb_id, media_type, title, original_title, year,
  overview_short?, poster_url?, vote_average?, popularity?}`; `overview_short` is
  capped near 240 characters, `year` is an integer from `release_date` /
  `first_air_date`, and `poster_url` is `https://image.tmdb.org/t/p/w500<poster_path>`
  (or `null`). Malformed entries are skipped and counted.
- **`movie_detail`** — args: `tmdb_id?` (positive int) or `query?` (title resolved to
  the first matching result), `media_type` (`movie` default | `tv`). Calls
  `GET https://api.themoviedb.org/3/movie/{id}` or `/tv/{id}` with
  `append_to_response=credits,external_ids,recommendations`. Returns `{ok, source,
  media_type, tmdb_id, resolved_from_query, result, fetched_at, attribution,
  terms_url, note}`. `result` is normalized to `{tmdb_id, media_type, title,
  original_title, tagline, overview, genres, runtime, release_date|first_air_date,
  status, vote_average, vote_count, poster_url, backdrop_url, homepage, imdb_id,
  cast_top, directors|creators, seasons?}`:
  - `runtime` is movie minutes, or the first positive TV `episode_run_time`;
  - `poster_url` uses w500, `backdrop_url` uses w780, TV season posters use w342;
  - `cast_top` is up to five `{name, character}` entries from `credits.cast`;
  - `directors` is de-duplicated movie crew with job `Director`; `creators` is TV
    `created_by` names; `seasons` (TV) is `{season_number, name, episode_count,
    air_date, poster_url}`;
  - `imdb_id` prefers top-level `imdb_id`, falling back to `external_ids.imdb_id`,
    and must match `tt` + 7–8 digits; `homepage` must be http/https.
  - A TMDB 404 or an empty query-resolution search returns `not_found`.
- **`movie_trending`** — args: `media` (`movie` default | `tv` | `all`), `window`
  (`day` | `week`, default `week`), `limit` (1–20, default 10). Calls
  `GET https://api.themoviedb.org/3/trending/{media}/{window}`. Returns `{ok,
  source, media_type, query, count, returned_by_api, total_results, skipped,
  results, fetched_at, attribution, terms_url, note}` with items normalized exactly
  as in `movie_search`. With `media=all`, TMDB person entries (and other non
  movie/TV entries) are skipped and counted in `skipped`.
- **`movie_ratings`** — args: `title?` or `imdb_id?` (at least one; `imdb_id` wins
  if both are given), `year?` for title lookups. Requires an OMDb key; without one
  it returns `ToolError` with `reason="missing_api_key"`. Calls
  `GET https://www.omdbapi.com/?apikey=…&t=<title>&y=<year>&plot=short&r=json` or
  `…&i=<imdb_id>&plot=short&r=json`. Returns `{ok, source, lookup_by, query,
  ratings, fetched_at, attribution, terms_url, note}`. Normalized `ratings`:
  `{title, year, rated, runtime, genres, director, actors, imdb_rating, imdb_votes,
  rotten_tomatoes, metacritic, plot, awards, imdb_id}`:
  - `year` is an integer for a plain year or a string for ranges like `"2010–2015"`;
  - `genres` and `actors` are lists split from OMDb's comma-separated fields;
  - `imdb_rating` is a float (0–10); `imdb_votes` is an integer (commas removed);
  - `rotten_tomatoes` is an integer percentage (from the `Ratings` `Rotten Tomatoes`
    entry, e.g. `87%` → `87`); `metacritic` is an integer 0–100 (from `Ratings`
    `Metacritic` or the `Metascore` field);
  - OMDb `"N/A"` values normalize to `null`/`[]`;
  - OMDb `Response:"False"` errors map to `not_found` (`Movie not found!`,
    `Incorrect IMDb ID.`), `http` (invalid/no API key, request limit), or
    `bad_upstream_response` (other upstream errors).

Limits: `tmdb_id` must be a positive 32-bit-sized integer; `query`/`title` ≤200
characters; `imdb_id` matches `tt` + 7 or 8 digits (case-insensitive input, returned
lowercase). Timeouts: `request_timeout_seconds` (1–120, default 15). Responses are
capped at 4 MiB.

## CLI

```
eva movie status [--json]
eva movie search QUERY [--year YYYY] [--media movie|tv] [--limit N] [--json]
eva movie detail [TMDB_ID] [--query TEXT] [--media movie|tv] [--json]
eva movie trending [--media movie|tv|all] [--window day|week] [--limit N] [--json]
eva movie ratings [--title TEXT] [--imdb-id ID] [--year YYYY] [--json]
```

Errors exit 1 with a `✗ …` line; `--json` prints the same payloads the tools return.
The root `movie` was checked statically on 2027-01-02 against Eva's CLI command
definitions and every eva-market plugin CLI root and is not used elsewhere, so no
`eva movie-desk` fallback alias was added.

## Attribution, terms and privacy

- **TMDB** requires the notice **"This product uses the TMDB API but is not endorsed
  or certified by TMDB."** Every TMDB tool response carries `attribution` with that
  sentence; show it when presenting TMDB data. TMDB's FAQ also requires using the
  TMDB logo in an About/Credits section and linking to <https://www.themoviedb.org/>.
  TMDB API Terms of Use (<https://www.themoviedb.org/documentation/api/terms-of-use>)
  condition API use on attribution, prohibit excessive bandwidth use and caching
  TMDB content for longer than six months, and restrict how TMDB content may be
  used. This plugin stores no cache; each call fetches live.
- **OMDb** data is contributed and maintained by its users
  (<https://www.omdbapi.com/>); ratings are third-party values (IMDb, Rotten
  Tomatoes, Metacritic) and may be stale or incomplete. Confirm current ratings on
  the source sites. No endorsement by IMDb, Rotten Tomatoes or Metacritic is implied.
- **Privacy:** no personal data is stored; no database, cache files or cookies are
  created. Each call sends only the query filters or TMDB/IMDb id you supply plus
  the relevant API key over HTTPS GET to `api.themoviedb.org` or
  `www.omdbapi.com`. No telemetry, background polling, subprocesses or extra
  dependencies; production uses only the Python standard library.
- **Artwork:** only URLs are returned (`image.tmdb.org` or OMDb fields); the plugin
  never downloads, caches or proxies images.

## Settings

- `tmdb_api_key` (secret, default `""`) — TMDB API v3 key; falls back to
  `TMDB_API_KEY`.
- `omdb_api_key` (secret, default `""`) — OMDb API key; falls back to
  `OMDB_API_KEY`.
- `request_timeout_seconds` (int, default 15, 1–120) — per-request HTTPS timeout.

## Files

`plugin.yaml`, `__init__.py`, `store.py`, `tools.py`, `cli.py`, `README.md`,
`LICENSE`, `.gitignore`, `assets/banner.png`, `tests/` (`conftest.py`,
`movie_desk_test_support.py`, `movie_desk_fixtures.py`, `test_movie_desk.py`,
`test_movie_desk_edges.py`). Production code uses only the Python standard library
(`urllib`, `json`, `os`, `re`, `math`, `time`, `datetime`).
