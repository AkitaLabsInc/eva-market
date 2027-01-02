# iptv-guide

Eva plugin `iptv-guide` — a searchable directory of free, publicly-listed live internet TV
channels built on [IPTV-org](https://iptv-org.github.io/) public data. Five tools
(toolset `iptv-guide`): `iptv_status`, `iptv_search`, `iptv_countries`, `iptv_channel`,
`iptv_streams`; CLI: `eva iptv status|search|countries|channel|streams`.

The plugin returns **stream links only**. It never downloads, validates, proxies or plays
video, and it never contacts a stream URL. No API key, no telemetry, no subprocesses, no
extra dependencies — production HTTP uses only the Python standard library `urllib` with
fixed HTTPS URLs, explicit timeouts, a bounded response size and a descriptive User-Agent.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `iptv_status` | none | Sources, settings, cache state/age, dataset counts, notes and disclaimer. **No network.** |
| `iptv_search` | `query?`, `country?`, `category?`, `limit` (1–50, default 20), `refresh?` | Channels grouped by channel id: `{channel_id, name, country, country_name, category, categories, language, logo, stream_url, quality, feed, source, source_notes, stream_count}` plus `matched`, `streams_matched`, `returned`, `truncated`, `cache`, `notes`, `disclaimer`. |
| `iptv_countries` | `limit` (1–250, default 100), `refresh?` | Countries sorted by name: `{code, name, flag, languages, playlist_url, cached, channel_count, playlist_not_found, cache_age_hours}`. |
| `iptv_channel` | `channel_id?` or `name?` (exact), `country?`, `refresh?` | One channel with `streams`: `{tvg_id, feed, quality, stream_url, source_notes}` plus `http_user_agent`/`http_referrer` when IPTV-org lists custom headers; adds `other_matches` when an exact name is ambiguous. |
| `iptv_streams` | `channel_id?` or `query?`, `country?`, `category?`, `limit` (1–50, default 20), `refresh?` | Flattened stream rows across a channel or search: `{channel_id, tvg_id, name, country, country_name, category, categories, language, logo, stream_url, quality, feed, source, source_notes}` (+ optional headers). |

Notes on arguments:

- `country` accepts two-letter codes from IPTV-org's `countries.json` (e.g. `US`, `CA`,
  `UK`, `DE`, `FR`). IPTV-org uses `UK` for the United Kingdom, so `GB` is accepted as an
  alias and mapped to `UK`.
- `category` is an IPTV-org category id, e.g. `news`, `sports`, `music`, `kids`,
  `documentary`, `movies`, `general` (31 ids in `categories.json`).
- `query` tokens are AND-matched, case-insensitively, against the channel name and channel
  id. With `country`, only that country's playlist is searched; without it, the global
  `index.m3u` is used.
- `limit` is clamped to 1–50 (capped further by the `max_results` setting). Countries
  clamp to 1–250.
- `channel_id` takes precedence over `name`. A channel id's country suffix picks the first
  playlist tried (e.g. `CBCNewsNetwork.ca` → `ca.m3u`); if not found there and no `country`
  was given, the global playlist is tried. Explicit `country` disables the global fallback.
- `name` must match the cleaned channel name (quality and `[flags]` stripped) exactly,
  case-insensitively. Once a channel id is resolved, all feeds of that channel in the
  loaded playlist are returned (e.g. `BBC News` → all `BBCNews.uk` feeds).
- `language` is always `null`: IPTV-org M3U playlists carry no per-channel language.
- Adult (`xxx`) entries are filtered from search/streams/channel unless `include_adult` is
  `true` or `category=xxx` is requested explicitly.

## CLI

```text
eva iptv status [--json]
eva iptv search [--query TEXT] [--country CC] [--category CAT] [--limit N] [--refresh] [--json]
eva iptv countries [--limit N] [--refresh] [--json]
eva iptv channel (--channel-id ID | --name NAME) [--country CC] [--refresh] [--json]
eva iptv streams (--channel-id ID | --query TEXT) [--country CC] [--category CAT] [--limit N] [--refresh] [--json]
```

`--channel-id` also accepts `--id`. Errors print `✗ <message>` and exit with status 1.

## Data sources (live-verified 2027-01-02)

| URL | HTTP | Size | Content |
| --- | --- | --- | --- |
| `https://iptv-org.github.io/api/countries.json` | 200 | 18,955 B | 250 countries (code, name, flag, languages) |
| `https://iptv-org.github.io/api/categories.json` | 200 | 2,870 B | 31 category ids |
| `https://iptv-org.github.io/api/languages.json` | 200 | 269,003 B | Not fetched (metadata keeps language codes only) |
| `https://iptv-org.github.io/api/channels.json` | 200 | 7,942,558 B (~7.9 MB) | **Not fetched** — too heavy; M3U carries what is needed |
| `https://iptv-org.github.io/api/streams.json` | 200 | 3,825,976 B (~3.8 MB) | **Not fetched** |
| `https://iptv-org.github.io/iptv/index.m3u` | 200 | 2,561,549 B (~2.5 MB) | 11,137 M3U entries → 11,123 http/https entries kept, 14 `rtmp://`/`srt://` skipped |
| `https://iptv-org.github.io/iptv/countries/us.m3u` | 200 | 346,801 B | 1,553 entries |
| `https://iptv-org.github.io/iptv/countries/ca.m3u` | 200 | 62,817 B | 264 entries |
| `https://iptv-org.github.io/iptv/countries/uk.m3u` | 200 | 75,543 B | 301 entries |
| `https://iptv-org.github.io/iptv/countries/gb.m3u` | 404 | — | IPTV-org uses `uk`; `GB` is aliased to `UK` |

Counts and sizes shift as IPTV-org updates its data. `index.m3u` is fetched only for
searches/lookups that need the global list; country-scoped searches use the much smaller
per-country playlist. A valid country with no published playlist returns HTTP 404, which
is cached as an empty `not_found` playlist and reported in notes rather than treated as a
crash.

### M3U parsing

Entries are parsed line-by-line (BOM and CRLF tolerated):

- quoted attributes in any order (`tvg-id`, `tvg-logo`, `group-title`, `http-user-agent`,
  `http-referrer`); display name after the last quoted attribute;
- `#EXTVLCOPT:http-user-agent=...` and `#EXTVLCOPT:http-referrer=...` lines between the
  `#EXTINF` line and the URL are folded into the entry;
- trailing `(720p)`/`(1080i)` quality and `[Geo-blocked]`/`[Not 24/7]` labels are split off
  the display name (`source_notes` carries the labels, plus a note when custom HTTP headers
  are listed); `[Not 24/7;Geo-blocked]` splits on `;`;
- `group-title` is split on `;` into lowercase category ids (`Undefined` dropped);
- `tvg-id="ChannelId.cc@Feed"` yields `channel_id`, `feed` and (for country playlists) the
  playlist country; in the global playlist the country comes from the id suffix;
- only `http://` and `https://` stream and logo URLs are kept (no whitespace/control
  characters, bounded length). `rtmp://`, `srt://`, `javascript:` and entries without a URL
  are skipped and counted.

## Caching

Cache files live in the plugin data directory (`<plugin data dir>/`, created on demand):

| File | Contents | Observed size after warm run |
| --- | --- | --- |
| `meta.json` | Countries + categories metadata | ~22 KB |
| `global.json` | Parsed `index.m3u` entries | ~3.5 MB (11,123 entries) |
| `playlists/<CC>.json` | Parsed country playlist entries (or `not_found`) | US ~495 KB, CA ~89 KB, UK ~103 KB |
| `manifest.json` | Counts, timestamps and source URLs for status/countries | < 1 KB |

- `cache_ttl_hours` (default 24, clamp 1–720) controls reuse. Expired entries are
  refetched on the next call for that scope.
- If a refetch fails, an existing cached copy is served with
  `cache.state = "stale_fallback"`, `cache.stale_fallback = true` and a `warning`; the
  original `fetched_at` is kept so the next call retries. Without a cached copy, a
  `ToolError` with `reason` `network_error`, `http_error`, `invalid_response` or
  `response_too_large` is returned.
- `refresh=true` ignores fresh cache for that call (metadata + playlist are refetched).
- Writes are atomic (temp file + `os.replace`). Corrupt or incomplete cache files are
  ignored and replaced. If the data directory is not writable, results are still returned
  with a cache-write warning.
- Cache keys: `GLOBAL` for `index.m3u` and the country code (`US`, `CA`, `UK`, ...) for
  country playlists.

## Configuration (`plugin.yaml`)

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `cache_ttl_hours` | int | 24 | Cache reuse window in hours (1–720). |
| `request_timeout_seconds` | int | 20 | Per-request timeout for IPTV-org downloads (1–120). |
| `max_results` | int | 50 | Hard cap for search/stream results (1–50); search default is 20. |
| `include_adult` | bool | false | Include `xxx`-tagged entries; otherwise filtered unless `category=xxx`. |

## Legal, safety and coverage caveats

- IPTV-org is a community-maintained **index of publicly available stream links**. It does
  not host or verify the streams. Many entries are unofficial, geo-restricted, offline,
  rate-limited, low quality or change without notice. The plugin does not test stream
  availability; check the link in a media player.
- Respect broadcaster rights, terms of service and local law in your jurisdiction. Do not
  redistribute, rebroadcast or record content you are not entitled to.
- The plugin never fetches, proxies or plays video, and never sends a request to any
  stream URL. Advertised `quality`, labels and custom header hints are copied from the
  IPTV-org M3U entry.
- Some streams list a custom `http_user_agent` and/or `http_referrer`; some players need
  those headers to play the link. They are returned as hints only.
- Language metadata is unavailable in M3U playlists and is returned as `null`.
- Channel counts, countries and available playlists depend on what IPTV-org currently
  publishes; country codes follow IPTV-org's list (`UK`, not `GB`).

## Tests

Offline tests use an injected fake fetcher and a temporary data directory; the production
`fetch_url` path is tested with a monkeypatched `urllib.request.urlopen`. From the Eva
checkout:

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/iptv-guide/tests -q
```

`tests/conftest.py` is copied verbatim from `sentinel-bridge`; `tests/iptv_guide_test_support.py`
maps `iptv-guide` to the `eva_iptv_guide_plugin` package name and is imported by the tests.
