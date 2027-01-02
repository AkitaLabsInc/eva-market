# music-desk

Eva plugin `music-desk` — keyless music metadata and discovery via the MusicBrainz Web
Service v2, with Cover Art Archive image URLs constructed (never fetched). Toolset
`music-desk`; CLI `eva music status|search|artist|releases`. See `plugin.yaml` for the
manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `music_status` | none | Sources, endpoints, limits, timeout, User-Agent, rate-limit etiquette, attribution and live-verification notes. No network. |
| `music_search` | `query` (1-200 chars), `entity?` (`artist` \| `release` \| `recording`, default `artist`), `limit?` (1-25, default 10) | `{ok, query, entity, limit, count, total, results, notes, attribution, fetched_at}`. |
| `music_artist` | `mbid` (artist UUID) | `{ok, mbid, name, sort_name, type, country, area, life_span, disambiguation, url_rels, release_groups, release_groups_count, release_groups_note, attribution, fetched_at}`. |
| `music_releases` | `query` (1-200 chars), `limit?` (1-25, default 10) | `{ok, query, limit, count, total, results, notes, attribution, fetched_at}`; each result is `{mbid, title, artist, primary_type, secondary_types, first_release_date, disambiguation, score, cover_url}`. |

Normalized `music_search` items:

- artist: `{entity, mbid, name, type, country, area, life_span, disambiguation, score}`
- release: `{entity, mbid, title, artist, type, date, country, status, track_count, disambiguation, score}`
- recording: `{entity, mbid, title, artist, type, date, country, length_ms, video, disambiguation, score}`

`music_artist` release groups are `{mbid, title, type, secondary_types, date,
disambiguation, cover_url}`, sorted by first-release date and capped at 25.
`cover_url` is always constructed as `https://coverartarchive.org/release-group/{mbid}/front-500`
and may return 404 when no cover art exists; it is never fetched.

## CLI

```
eva music status [--json]
eva music search <query> [--entity artist|release|recording] [--limit N] [--json]
eva music artist <mbid> [--json]
eva music releases <query> [--limit N] [--json]
```

Errors exit 1 with `✗ ...`. The CLI root `music` was checked statically on 2027-01-02
against Eva's built-in commands and eva-market plugin CLI roots and does not conflict; no
`eva music-desk` fallback alias is needed.

## Endpoints (live-verified 2027-01-02 UTC)

- Artist search: `https://musicbrainz.org/ws/2/artist/?query=&fmt=json&limit=` → HTTP 200
  `{count, offset, artists: [...]}` with `id`, `name`, `sort-name`, `type`, `country`,
  `area`, `life-span`, `disambiguation`, `score`.
- Release search: `https://musicbrainz.org/ws/2/release/?query=&fmt=json&limit=&inc=artists`
  → HTTP 200 `{count, offset, releases: [...]}` with `artist-credit`, `release-group`,
  `date`, `country`, `status`, `track-count`.
- Recording search: `https://musicbrainz.org/ws/2/recording/?query=&fmt=json&limit=` →
  HTTP 200 `{count, offset, recordings: [...]}` with `length`, `video`,
  `first-release-date`, `artist-credit`.
- Release-group search: `https://musicbrainz.org/ws/2/release-group/?query=&fmt=json&limit=`
  → HTTP 200 `{count, offset, release-groups: [...]}` with `primary-type`,
  `first-release-date`, `artist-credit`.
- Artist lookup: `https://musicbrainz.org/ws/2/artist/{mbid}?inc=release-groups+url-rels&fmt=json`
  → HTTP 200 with `relations` (URL rels) and `release-groups` (MusicBrainz returns at most
  25).
- Cover Art Archive: `https://coverartarchive.org/release-group/{mbid}` returned HTTP 200
  JSON `{images: [...]}` for a release group with art and HTTP 404 for one without;
  `https://coverartarchive.org/release-group/{mbid}/front-500` returned HTTP 200
  `image/jpeg` (50220 bytes) for Miles Davis *Kind of Blue*
  (`8e8a594f-2175-38c7-a871-abb68ec363e7`), HTTP 404 when no art exists, and HTTP 400 for a
  malformed MBID. The plugin only constructs the URL.

**Live caveat:** MusicBrainz intermittently answered HTTP 503
`{"error": "The MusicBrainz web server is currently busy. Please try again later."}` with
`Retry-After: 1` and `X-RateLimit-Zone: global` (also under the 400/2000 per-window rate
limits). Most retries succeeded; one smoke call exhausted 3 attempts. The plugin therefore
retries HTTP 429 and 502/503/504 up to 3 times with waits of 1.2 s, 2.4 s and 3.6 s
(honouring `Retry-After` up to 6 s).

Production code uses only the Python standard library (`urllib`) — HTTPS GETs with a
meaningful `User-Agent` (default `Eva Music Desk/0.1 (contact@example.invalid)`,
configurable via the `user_agent` setting), requests paced at least 1.1 s apart, a
per-request timeout (default 15 s, 5-60) and a 4 MiB response cap. No keys, telemetry,
subprocesses, disk writes or image downloads.

## Rate-limit etiquette

MusicBrainz's API terms require a meaningful `User-Agent` with contact information and ask
clients to average at most **one request per second**. This plugin:

- sends the `user_agent` setting (set a real contact URL/email for wide deployment);
- paces every request at least 1.1 s apart (module-level monotonic timestamp);
- makes one request per tool call (no hidden fan-out);
- retries transient 429/502/503/504 answers with increasing waits, capped at 6 s.

## Attribution and licensing

- **MusicBrainz:** core data is **CC0** (public domain dedication); supplementary data is
  **CC BY-NC-SA 3.0**. Attribute MusicBrainz and cite the MBID.
- **Cover Art Archive:** images are **copyrighted by their respective copyright owners**;
  do not assume reuse rights. The plugin returns URLs only and never downloads images.
- Metadata is community-maintained and can be incomplete or change.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/music-desk/tests -q
```
