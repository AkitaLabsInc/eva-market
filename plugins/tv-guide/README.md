# tv-guide

Eva plugin `tv-guide` — TV listings and show lookup from the keyless TVmaze
public API. A first-party plugin in `AkitaLabsInc/eva-market`.

- **Tools** (toolset `tv-guide`): `tv_status`, `tv_schedule`, `tv_search`, `tv_show`
- **CLI**: `eva tv status | schedule | search | show`
- **API**: TVmaze public REST API — no API key
- **Runtime**: Python standard library `urllib` only; no telemetry, subprocesses,
  extra dependencies, files, cache or background work
- **Requires**: Eva `>=1.1.0`

## Install

```bash
eva plugins install tv-guide --enable
```

No key or account is needed. TVmaze asks for a descriptive User-Agent and rate
limits clients to at least 20 calls per 10 seconds per IP; the plugin sends
`EvaTvGuide/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)` and
makes one request per tool call.

## Tools

### `tv_status`

No arguments and no network request. Reports endpoints, the ISO 3166-1
alpha-2 country note, timeout and limits:

```json
{
  "ok": true,
  "configured": true,
  "plugin": "tv-guide",
  "version": "0.1.0",
  "key_required": false,
  "sources": {
    "web_schedule": "https://api.tvmaze.com/schedule/web",
    "schedule": "https://api.tvmaze.com/schedule",
    "search": "https://api.tvmaze.com/search/shows",
    "show": "https://api.tvmaze.com/shows/{show_id}"
  },
  "supported_countries": ["US", "CA", "GB", "AU", "..."],
  "supported_countries_note": "TVmaze schedule endpoints accept ISO 3166-1 alpha-2 country codes (US, CA, GB, etc.); the ISO code for the United Kingdom is GB, not UK. Coverage varies by country, channel and date, and an empty schedule is a normal response when TVmaze has no listings for that day.",
  "request_timeout_seconds": 15,
  "timeouts": {"request_timeout_seconds": 15, "connect_seconds": 15},
  "limits": {
    "max_schedule_limit": 50,
    "default_schedule_limit": 50,
    "max_search_limit": 20,
    "default_search_limit": 10
  }
}
```

### `tv_schedule`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `country` | str | `"US"` | ISO 3166-1 alpha-2 country code; use `GB` for the United Kingdom |
| `date` | str \| null | `null` | Single date `YYYY-MM-DD`; omit for today (UTC) |
| `genre` | str \| null | `null` | Optional case-insensitive exact genre filter (e.g. `Drama`) |
| `limit` | int | `50` | Maximum items returned (1–50) |

Calls `GET https://api.tvmaze.com/schedule/web?date=YYYY-MM-DD&country=XX`
with URL-encoded parameters. **This is TVmaze's web/streaming schedule**: it
returns episodes from web channels (and local web channels for the selected
country), not a full cable or broadcast-network EPG. TVmaze's documented
`/schedule` endpoint carries country-tied network listings, but this plugin
does not query it.

Returns:

```json
{
  "ok": true,
  "plugin": "tv-guide",
  "service": "TVmaze web schedule",
  "country": "US",
  "date": "2027-01-02",
  "genre": null,
  "limit": 50,
  "count": 2,
  "matched": 2,
  "total": 2,
  "skipped": 0,
  "truncated": false,
  "items": [
    {
      "show_id": 78500,
      "title": "ABC News Live Weekend",
      "episode_title": "Episode 1",
      "season": 2027,
      "number": 1,
      "airtime": "10:00",
      "airstamp": "2027-01-02T15:00:00Z",
      "runtime_min": null,
      "network": "ABC News Live",
      "channel": "ABC News Live",
      "country": "US",
      "summary_short": null,
      "url": "https://www.tvmaze.com/episodes/3873171/..."
    }
  ],
  "episodes": ["...same array as items..."],
  "source": "https://api.tvmaze.com/schedule/web?date=2027-01-02&country=US",
  "fetched_at": "2027-01-02T05:45:00Z",
  "note": "TVmaze's web schedule lists web-channel/streaming episodes..."
}
```

- `network` is the show's broadcast network or, when none is listed, its web
  channel (so the required field is still populated for web-only listings);
  `channel` separately carries the web channel name when present. Either is
  `null` only when the show has neither.
- `airstamp` is normalized to UTC (`YYYY-MM-DDTHH:MM:SSZ`). `airtime` is the
  airtime as published by TVmaze (without a timezone).
- `summary_short` is plain text (HTML stripped and clipped to 240 characters).
- `genre` is applied client-side after fetching the day, before `limit`.
- Invalid country/date/genre/limit and TVmaze errors return a `ToolError` with a
  `reason` (`invalid_country`, `invalid_date`, `invalid_limit`,
  `invalid_arguments`, `bad_upstream_response`, `network_error`, `rate_limited`,
  `not_found`, etc.).

### `tv_search`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | str | required | Show name or partial name |
| `limit` | int | `10` | Maximum results (1–20) |

Calls `GET https://api.tvmaze.com/search/shows?q=<query>` and preserves TVmaze
relevance order. Returns `{ok, plugin, service, query, limit, count, results,
shows, skipped, source, fetched_at, note}`. `results` (also exposed as `shows`)
contains normalized shows:

```json
{
  "id": 44933,
  "name": "Severance",
  "genres": ["Drama", "Science-Fiction", "Mystery"],
  "premiered": "2022-02-18",
  "status": "Running",
  "network": "Apple TV",
  "summary_short": "Mark Scout leads a team at Lumon Industries...",
  "url": "https://www.tvmaze.com/shows/44933/severance"
}
```

`network` falls back to the show's web channel (`Apple TV`) when no broadcast
network is listed.

### `tv_show`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `show_id` | int | required | Positive TVmaze show id (from `tv_search`) |

Calls `GET https://api.tvmaze.com/shows/{id}?embed=episodes`. Returns
`{ok, plugin, service, show_id, show, next_episode, last_episode, source,
fetched_at, note}`. `show` includes `id`, `name`, `url`, `type`, `language`,
`genres`, `status`, `premiered`, `ended`, `runtime_min`, `average_runtime_min`,
`network`, `channel`, `country`, `rating`, `official_site`, `summary_short` and
`image`. Each episode object includes `id`, `episode_title`, `season`, `number`,
`airdate`, `airtime`, `airstamp`, `runtime_min`, `summary_short` and `url`.

`next_episode` and `last_episode` follow TVmaze's `_links.nextepisode` /
`_links.previousepisode` when present, otherwise the nearest embedded episodes
by `airstamp` relative to the current UTC time. Either is `null` when TVmaze has
no such episode. Missing shows return a `ToolError` with `reason: not_found`.

## Settings (`plugins.entries.tv-guide.settings`)

| Key | Default | Purpose |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request HTTP timeout, clamped to 1–120 seconds |

## CLI

```bash
eva tv status [--json]
eva tv schedule [--country US] [--date YYYY-MM-DD] [--genre Drama] [--limit 50] [--json]
eva tv search "Severance" [--limit 10] [--json]
eva tv show 44933 [--json]
```

CLI errors return exit status `1` with a `✗ …` message. Tool handlers return a
`hermes_sdk.ToolError` (never raise it) on expected errors.

## Coverage and caveats

- **Web schedule only:** `/schedule/web` offers web-channel/streaming listings,
  not a full cable EPG. Use TVmaze's website or another EPG source when you need
  broadcast/cable lineups. The tool deliberately labels this in every response.
- **Coverage varies:** a 200 response with an empty list is normal when TVmaze
  has no web-channel listings for that country and date. Live checks on
  2027-01-02 returned 2 US web listings, while CA and GB returned `[]` (HTTP 200).
- **Country codes:** ISO 3166-1 alpha-2; `GB` not `UK`; unknown-but-syntactically
  valid codes are passed to TVmaze and usually return an empty list.
- **Times:** `airstamp` is converted to UTC when parseable; `airtime` has no
  timezone attached by TVmaze. TVmaze caches responses for up to 60 minutes.
- **Terms and attribution:** TVmaze data and marks belong to TVmaze; review its
  terms before redistribution. Plugin code is MIT (Akita Labs).
- No API key, telemetry, subprocesses, disk writes, cache or background polling.

## Verification

Live endpoints checked on 2027-01-02 (UTC):

- `GET https://api.tvmaze.com/schedule/web?date=2027-01-02&country=US` → HTTP 200,
  JSON array of 2 episodes (webChannel populated, network null).
- `GET https://api.tvmaze.com/schedule/web?date=2027-01-02&country=CA` and
  `country=GB` → HTTP 200, `[]` (successful empty coverage, not an error).
- `GET https://api.tvmaze.com/schedule?date=2027-01-02&country=US` → HTTP 200,
  JSON array of 34 network/local-channel episodes; documented but not used by
  `tv_schedule`.
- `GET https://api.tvmaze.com/search/shows?q=severance` → HTTP 200, 3 wrapped
  `{score, show}` items.
- `GET https://api.tvmaze.com/shows/44933?embed=episodes` and
  `/shows/78500?embed=episodes` → HTTP 200 with `_embedded.episodes` and
  `_links.previousepisode` / `_links.nextepisode`.

Offline tests (fake fetcher + monkeypatched `urllib.request.urlopen`):

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/tv-guide/tests -q
```

## Licence

Plugin code MIT (Akita Labs). TVmaze data and marks belong to TVmaze; no logos
or assets are bundled.
