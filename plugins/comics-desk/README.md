# comics-desk

Eva plugin `comics-desk` — xkcd latest comic, lookup by number and random comic
selection from the keyless xkcd JSON endpoints. Read-only, no API key, no database,
no cache.

## Install

From Eva Market (when published) or from this checkout:

```bash
eva plugins install comics-desk --enable
# or, from a local clone:
eva plugins validate /path/to/plugins/comics-desk --require-sdk
cp -R plugins/comics-desk "$HERMES_HOME/plugins/comics-desk"
eva plugins enable comics-desk
```

Requires Eva / `hermes_sdk` >= 1.1.0. No Python dependencies beyond the standard
library.

## Tools (toolset `comics-desk`)

| Tool | Arguments | Returns |
|---|---|---|
| `comics_status` | none (no network) | `{ok, plugin, version, verified_at, checked_at, latest_verified_num, latest_verified, coverage, limits, attribution, license, sources, settings, caveats}`. Source facts, latest verified number, CC BY-NC 2.5 attribution, no-search-API and missing-number caveats. |
| `comics_latest` | none | `{ok, source:"xkcd", fetched_at, latest:true, num, title, date, alt, img, url, explain_url, transcript?, news?, link?}` from `https://xkcd.com/info.0.json`. |
| `comics_get` | `num` (integer >= 1) | Same comic shape from `https://xkcd.com/{num}/info.0.json`: `{ok, source, fetched_at, num, title, date, alt, img, url, explain_url, transcript?, news?, link?}`. Missing number -> `ToolError` reason `not_found`. |
| `comics_random` | none | Fetches latest for the upper bound, picks a random number 1..latest, returns the comic shape plus `{random:true, latest_num}`. Retries up to 3 picks if a pick returns 404. |

Comic normalization:

- `num` — integer comic number.
- `title` — `title` when present, falling back to `safe_title`.
- `date` — `YYYY-MM-DD` built from xkcd's `year`, `month`, `day` strings (`null` if the
  upstream fields are not valid).
- `alt` — alt text (part of the joke; returned even when empty).
- `img` — image URL on `imgs.xkcd.com`.
- `url` — `https://xkcd.com/{num}/`.
- `explain_url` — `https://www.explainxkcd.com/wiki/index.php/{num}` (community wiki,
  not an official xkcd page).
- `transcript` — included only when xkcd returns a non-empty value; omitted when `""`.
- `news` / `link` — included only when non-empty.

Handlers return a `hermes_sdk.ToolError` (`{message, details:{reason}}`) instead of
raising. Reasons: `invalid_num`, `not_found`, `http`, `network`, `too_large`,
`bad_upstream_response`, `error`.

## CLI

```bash
eva comics status [--json]
eva comics latest [--json]
eva comics get 1 [--json]
eva comics random [--json]
```

Errors print `✗ …` and exit 1.

## Data source (live-verified 2027-01-02)

- `GET https://xkcd.com/info.0.json` → HTTP 200 JSON with fields `num`, `title`,
  `safe_title`, `alt`, `transcript`, `img`, `year`, `month`, `day`, `news`, `link`.
  Live value: `num` 3345, `title`/`safe_title` `"Cover"`, `year` `"2027"`, `month` `"1"`,
  `day` `"1"`, `transcript` `""`, `img` `https://imgs.xkcd.com/comics/cover.png`.
- `GET https://xkcd.com/1/info.0.json` → HTTP 200 with `num` 1, `title` `"Barrel -
  Part 1"`, `year` `"2006"`, `month` `"1"`, `day` `"1"`, a non-empty `transcript`, and
  `img` `https://imgs.xkcd.com/comics/barrel_cropped_(1).jpg`.
- `GET https://xkcd.com/9999999/info.0.json` and
  `GET https://xkcd.com/404/info.0.json` → HTTP 404 (comic #404 intentionally does not
  exist). `comics_get` maps HTTP 404 to `ToolError` reason `not_found`.
- `GET https://xkcd.com/3345/` → HTTP 200 (human comic page);
  `GET https://www.explainxkcd.com/wiki/index.php/3345` → HTTP 200 (community wiki).
- `GET https://xkcd.com/license.html` → HTTP 200 linking to
  `https://creativecommons.org/licenses/by-nc/2.5/`.
- **No search API.** xkcd exposes only the latest JSON (`info.0.json`) and per-number
  JSON (`https://xkcd.com/{num}/info.0.json`); there is no keyword/title/transcript
  search endpoint. Do not claim search; to find a comic, browse numbers or search locally
  over comics you have fetched.

## Attribution and licence

xkcd is by **Randall Munroe**, licensed **CC BY-NC 2.5**
(https://creativecommons.org/licenses/by-nc/2.5/). Credit `xkcd` and link to
https://xkcd.com/ when reproducing comics, images, alt text, transcripts or other
content; do not use the material commercially without permission. `alt` text is part of
the work and should travel with the comic.

## Settings

Set with `eva config set --force plugins.entries.comics-desk.settings.<key> <value>`.

| Setting | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 15 | Per-request timeout (clamped 1–120 s). |

## Caveats

- **Alt text is part of the joke.** Do not strip it when sharing a comic.
- **Transcripts are optional.** Many comics have no `transcript` (the latest on
  2027-01-02 returned `""`); some older ones have reader-written text. Never present a
  missing transcript as the comic having no text.
- **Not every number exists.** Numbers run from 1 to the current latest, but missing
  numbers (notably #404) return HTTP 404 and are surfaced as `not_found`; `comics_random`
  retries up to 3 picks when it lands on one.
- **`explain_url` is a community wiki.** explain xkcd is reader-maintained and not
  official; it can lag or be missing for obscure or very new comics.
- **Live, uncached data.** The JSON reflects xkcd at call time; there is no local cache
  or offline archive.
- **No affiliation.** This plugin is not affiliated with or endorsed by xkcd or Randall
  Munroe.

## Disclosure

Read-only HTTPS `GET` requests with a timeout only to the fixed host `xkcd.com`
(`/info.0.json` and `/{num}/info.0.json`). The `imgs.xkcd.com` and `explainxkcd.com`
URLs returned in results are informational only and never fetched. No API keys,
credentials, files, cache, database, telemetry or subprocesses. Tool arguments cannot
change the host or contain URLs.

## Tests

Offline (fake fetcher and monkeypatched `urllib.request.urlopen`; no network):

```bash
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/comics-desk/tests -q
```

## Platform notes

Pure Python standard library (`json`, `urllib`, `secrets`, `datetime`); no compiled
extensions. Works on NetBSD, FreeBSD, Linux, macOS and Windows wherever Eva runs.
