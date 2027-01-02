# podcast-scout

Eva plugin `podcast-scout` — podcast discovery through the keyless Apple iTunes
Search API, RSS episode parsing, and optional Podcast Index merging/trending.
See `plugin.yaml` for the manifest.

## Tools and CLI

- `podcast_status()` — providers, credential presence (never values), limits,
  attribution and notes. No network request.
- `podcast_search(query, limit?)` — Apple iTunes Search primary, optional Podcast
  Index merge, deduped by canonical feed URL. Returns normalized
  `{id, title, artist, feed_url, artwork, genres, episode_count, source}` rows
  with `source` = `apple`, `podcastindex` or `apple+podcastindex`.
- `podcast_episodes(feed_url? | podcast_id?, limit?)` — fetch and parse a
  podcast RSS feed (or resolve an Apple podcast id to its `feedUrl`) into the
  latest episodes `{title, published, duration_seconds, episode_url, audio_url,
  description_short}`.
- `podcast_trending(limit?)` — Podcast Index `/podcasts/trending`; returns
  `ToolError` reason `missing_key` with setup guidance unless both key and
  secret are configured.

```
eva podcast status [--json]
eva podcast search QUERY [--limit N] [--json]
eva podcast episodes FEED_URL [--limit N] [--json]
eva podcast episodes --id PODCAST_ID [--limit N] [--json]
eva podcast trending [--limit N] [--json]
```

CLI failures exit 1 with `✗ …`. Tools return `hermes_sdk.ToolError` (never
raise) with `details.reason` such as `invalid_query`, `invalid_url`,
`invalid_id`, `invalid_arguments`, `missing_key`, `auth`, `not_found`,
`no_feed`, `http`, `network`, `too_large`, `bad_upstream_response`,
`unsupported_feed` or `error`.

## Sources and endpoints

- **Apple Podcasts Search API (keyless, primary)** —
  `GET https://itunes.apple.com/search?media=podcast&entity=podcast&term=QUERY&limit=N`
  (tool limit max 25; Apple API allows up to 50) and
  `GET https://itunes.apple.com/lookup?id=ID&entity=podcast` for resolving an
  Apple id to a feed URL.
- **Publisher RSS feed** — fetched only when an http/https `feed_url` is
  supplied (or resolved from Apple), capped at 4 MiB, parsed with
  `xml.etree.ElementTree`.
- **Podcast Index (optional)** — base `https://api.podcastindex.org/api/1.0`,
  endpoints `/search/byterm?q=&max=`, `/podcasts/trending?max=`,
  `/episodes/bypodcastguid?guid=&max=` and `/episodes/byid?id=`. Requests carry
  `User-Agent`, `X-Auth-Key`, `X-Auth-Date` (UTC epoch seconds) and
  `Authorization = sha1(api_key + api_secret + date)` (lowercase hex).

## Settings and keys

- `request_timeout_seconds` (int, default 15, 1–120).
- `default_search_limit`, `default_episodes_limit`, `default_trending_limit`
  (1–25, default 10).
- `podcast_index_api_key` / `podcast_index_api_secret` (secret) or
  `PODCASTINDEX_API_KEY` / `PODCASTINDEX_API_SECRET`. A non-empty setting wins
  over the environment. Both are required for Podcast Index; without them
  search still uses Apple and `podcast_trending` returns `missing_key`.
  Credentials are sent only to `api.podcastindex.org` and never echoed in
  status, results, errors or CLI output. Register at
  <https://api.podcastindex.org/>.

## Feed and SSRF safety

- `feed_url` must be an absolute `http://` or `https://` URL, with no embedded
  `user:pass@` credentials, whitespace/control characters or host-less value.
  Other schemes (`file:`, `ftp:`, `javascript:`, relative paths) are rejected
  before any fetch.
- Feed requests use a descriptive User-Agent, a per-request timeout and a
  4 MiB body cap; XML parsing is defensive and non-RSS/Atom input is rejected.
- Only the feed URL is fetched. Enclosure/audio, episode, artwork and image URLs
  are returned as metadata and are never downloaded or requested.
- Private, restricted or removed feeds are reported honestly: HTTP 401/403 as
  `http` ("not public"), 404 as `not_found`, malformed XML/HTML as
  `bad_upstream_response`.

## Live verification (2027-01-02) and caveats

- Apple `GET /search?media=podcast&entity=podcast` returned HTTP 200 with
  `wrapperType: track`, `kind: podcast`, `collectionId`, `feedUrl`, artwork,
  `genres` and `trackCount`. `entity=podcastEpisode` search and
  `GET /lookup?id=ID&entity=podcastEpisode` also answered HTTP 200 with episode
  rows on that date, but Apple has not always supported episode search, so
  `podcast_episodes` parses RSS rather than relying on it.
- Live feeds were 1.6 MB and 3.5 MB, with `itunes:duration` as seconds
  (`4718`) or `HH:MM:SS`, RFC 2822 `pubDate`, HTML descriptions and enclosure
  URLs — hence the 4 MiB feed cap and HTML stripping.
- Podcast Index OpenAPI 1.12.1 (fetched 2027-01-02) documents the four
  endpoints and auth headers above. Live unauthenticated probes returned HTTP
  403 with a vague User-Agent and HTTP 401 with a descriptive one; authenticated
  200 responses were **not** live-probed without credentials, so Podcast Index
  normalization follows the published schema and handles missing fields.
- Directory metadata can be stale or incomplete; episode durations are
  publisher-supplied; RSS `pubDate` values are normalized to UTC when parseable
  (otherwise `published: null`). Episode and audio links may expire or require
  authentication.
- Apple's Search API promotional-content terms apply
  (<https://performance-partners.apple.com/search-api>): attribute Apple
  Podcasts, do not present artwork/promotional content as independent
  entertainment or as stock imagery, and keep store links proximate to
  promoted content. Podcast Index Terms of Service v2.0 apply
  (<https://api.podcastindex.org/tos_v2.0.html>): free for lawful use, no
  proxying the API as a public service, no bulk scraping, keep credentials
  confidential and use an identifying User-Agent.
- No telemetry, subprocesses, cache, database or audio downloads; production
  transport is Python stdlib `urllib` only.

## Tests

From `/srv/eva-agent`:

```
timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/podcast-scout/tests -q
```

Tests are offline (`fake fetcher` / monkeypatched `urlopen`).
