# radio-dial

Eva plugin `radio-dial` — live internet radio directory lookup through the
keyless, community-run Radio Browser API. A first-party plugin in
`AkitaLabsInc/eva-market`.

- **Tools** (toolset `radio-dial`): `radio_status`, `radio_search`, `radio_top`, `radio_station`
- **CLI**: `eva radio status | search | top | station`
- **API**: Radio Browser public mirrors — no API key
- **Runtime**: Python standard library `urllib` only; no telemetry, subprocesses,
  extra dependencies, files, cache or background work
- **Requires**: Eva `>=1.1.0`

## Install

```bash
eva plugins install radio-dial --enable
```

No key or account is needed. Radio Browser asks clients to send a descriptive
User-Agent; the plugin sends
`EvaRadioDial/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)`.
The default API base is the verified load-balanced mirror
`https://all.api.radio-browser.info`; override `base_url` in settings if a
mirror is slow or unavailable.

## Tools

### `radio_status`

No arguments and no network request. Reports the configured mirror, known
mirrors, endpoints, timeout and limits:

```json
{
  "ok": true,
  "configured": true,
  "plugin": "radio-dial",
  "version": "0.1.0",
  "key_required": false,
  "base_url": "https://all.api.radio-browser.info",
  "default_base_url": "https://all.api.radio-browser.info",
  "mirrors": [
    "https://all.api.radio-browser.info",
    "https://de1.api.radio-browser.info",
    "https://de2.api.radio-browser.info",
    "https://at1.api.radio-browser.info",
    "https://fi1.api.radio-browser.info"
  ],
  "sources": {
    "api": "https://all.api.radio-browser.info",
    "search": "https://all.api.radio-browser.info/json/stations/search",
    "topclick": "https://all.api.radio-browser.info/json/stations/topclick/{limit}",
    "byuuid": "https://all.api.radio-browser.info/json/stations/byuuid/{uuid}"
  },
  "request_timeout_seconds": 15,
  "limits": {"max_limit": 50, "default_search_limit": 20, "default_top_limit": 20},
  "user_agent": "EvaRadioDial/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
}
```

### `radio_search`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | str \| null | `null` | Station name search text |
| `country` | str \| null | `null` | ISO 3166-1 alpha-2 country code (e.g. `US`, `CA`, `GB`) |
| `tag` | str \| null | `null` | Tag/genre filter (e.g. `jazz`) |
| `language` | str \| null | `null` | Language filter (e.g. `english`) |
| `limit` | int | `20` | Maximum stations (1–50) |

Calls:

```
GET {base_url}/json/stations/search
    ?name=<query>&countrycode=<CC>&tag=<tag>&language=<lang>
    &limit=<N>&hidebroken=true&order=clickcount&reverse=true
```

Omitted filters are not sent. Returns `{ok, plugin, service, base_url, query,
name, country, countrycode, tag, language, limit, count, matched, total,
skipped, stations, items, source, fetched_at, note}`. `stations` (also exposed
as `items`) contains normalized stations:

```json
{
  "uuid": "d28420a4-eccf-47a2-ace1-088c7e7cb7e0",
  "name": "101 SMOOTH JAZZ",
  "country": "The United States Of America",
  "countrycode": "US",
  "language": "english",
  "tags": "easy listening,jazz,smooth jazz",
  "codec": "MP3",
  "bitrate": 192,
  "homepage": "http://101smoothjazz.com/",
  "favicon": "http://101smoothjazz.com/favicon.ico",
  "stream_url": "http://jking.cdnstream1.com/b22139_128mp3",
  "votes": 1014,
  "clickcount": 3892
}
```

- `stream_url` is taken from Radio Browser's `url_resolved` only when it is a
  valid `http://` or `https://` URL. If `url_resolved` is absent, a valid
  `http/https` `url` is used; an unsafe value (e.g. `javascript:`) is never
  returned (it becomes `null`). `homepage` and `favicon` are similarly limited
  to http/https or `null`.
- `tags` and `language` are the directory's raw comma-separated strings.
- Stations with malformed/missing UUIDs are skipped and counted in `skipped`.
- Invalid country/limit and Radio Browser errors return a `ToolError` with a
  `reason` (`invalid_country`, `invalid_limit`, `invalid_arguments`,
  `invalid_base_url`, `network_error`, `rate_limited`, etc.).

### `radio_top`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `country` | str \| null | `null` | Optional ISO 3166-1 alpha-2 country filter |
| `limit` | int | `20` | Maximum stations (1–50) |

Without `country`, calls `GET {base_url}/json/stations/topclick/{limit}`.
With `country`, calls:

```
GET {base_url}/json/stations/search?countrycode=XX&limit=N&hidebroken=true&order=clickcount&reverse=true
```

The live-verified reason for the split: the `topclick` endpoint ignores a
`countrycode` query parameter (it returns global top stations even when one is
supplied), so a country filter must use the search endpoint's click-count order.
Results are sorted by `clickcount` descending, then `votes` descending. Returns
the same envelope as `radio_search` plus `order: "clickcount"`.

### `radio_station`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `uuid` | str | required | Canonical station UUID (8-4-4-4-12 hex digits) |

Validates the UUID locally, then calls
`GET {base_url}/json/stations/byuuid/{uuid}`. Returns `{ok, plugin, service,
base_url, uuid, station, stream_url, source, fetched_at, note}`. `stream_url`
is repeated at top level for convenience and is also on `station`. Unknown
UUIDs return a `ToolError` with `reason: not_found`; malformed UUIDs return
`reason: invalid_uuid` without a network request.

## Settings (`plugins.entries.radio-dial.settings`)

| Key | Default | Purpose |
|---|---|---|
| `base_url` | `https://all.api.radio-browser.info` | HTTPS Radio Browser mirror base URL; no credentials/query/fragment |
| `request_timeout_seconds` | `15` | Per-request HTTP timeout, clamped to 1–120 seconds |

## CLI

```bash
eva radio status [--json]
eva radio search ["jazz"] [--country US] [--tag jazz] [--language english] [--limit 20] [--json]
eva radio top [--country CA] [--limit 20] [--json]
eva radio station d28420a4-eccf-47a2-ace1-088c7e7cb7e0 [--json]
```

CLI errors return exit status `1` with a `✗ …` message. Tool handlers return a
`hermes_sdk.ToolError` (never raise it) on expected errors.

## Coverage and caveats

- **Community directory:** Radio Browser stations are community-maintained.
  Streams may go offline, change URLs, be geo-restricted or be mislabelled.
  `hidebroken=true` reduces dead entries but does not guarantee playback.
- **No audio proxying:** the plugin only queries directory JSON. It never fetches,
  proxies, records or auto-plays an audio stream; `stream_url` is for the
  operator's own player. Respect broadcasters' copyright terms and local law.
- **URL safety:** stream/homepage/favicon URLs from directory data are validated
  to be absolute `http`/`https` URLs with a host before being returned.
- **Mirrors:** `https://all.api.radio-browser.info` is the default and resolves
  across mirrors. On 2027-01-02, `all`, `de1`, `de2`, `at1` and `fi1` answered
  HTTP 200; `nl1` did not resolve and is not listed. Servers sync every few
  minutes and answers are cached up to 10 minutes, so mirrors can differ.
- **Etiquette:** send a descriptive User-Agent (done), make a single request per
  call, and do not scrape aggressively. No API key is required.
- **Terms:** Radio Browser data is public domain under the project's stated
  freedoms; station names, streams and marks belong to their broadcasters.
  Plugin code is MIT (Akita Labs).
- No telemetry, subprocesses, disk writes, cache or background polling.

## Verification

Live endpoints checked on 2027-01-02 (UTC) with the `EvaRadioDial/0.1`
User-Agent:

- `GET https://all.api.radio-browser.info/json/stats` → HTTP 200 for `all`,
  `de1`, `de2`, `at1`, `fi1`; `nl1` DNS failure.
- `GET /json/stations/search?name=jazz&order=clickcount&reverse=true&limit=2&hidebroken=true`
  → HTTP 200, 2 stations.
- `GET /json/stations/search?countrycode=CA&tag=jazz&language=english&limit=3&hidebroken=true&order=clickcount&reverse=true`
  → HTTP 200, 3 CA stations.
- `GET /json/stations/topclick/5` and `/topclick/50` → HTTP 200, 5 and 50
  stations. `/topclick/` (trailing slash) returns `[]` and is not used.
- `GET /json/stations/topclick/5?countrycode=CA` → HTTP 200 but returned global
  stations (countrycode ignored), confirming why `radio_top` switches to the
  search endpoint for country filtering.
- `GET /json/stations/byuuid/d28420a4-eccf-47a2-ace1-088c7e7cb7e0` → HTTP 200,
  one station; an invalid UUID string returns HTTP 200 `[]` (hence local UUID
  validation + `not_found` handling).

Offline tests (fake fetcher + monkeypatched `urllib.request.urlopen`):

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/radio-dial/tests -q
```

## Licence

Plugin code MIT (Akita Labs). Radio Browser data is public domain under its
stated freedoms; station marks and streams belong to their broadcasters. No
logos or assets are bundled.
