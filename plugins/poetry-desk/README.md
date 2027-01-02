# Poetry Desk

[PoetryDB](https://poetrydb.org) poetry discovery for Eva — a first-party plugin in
the `AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `poetry-desk`): `poetry_status`, `poetry_authors`, `poetry_search`, `poetry_random`
- **CLI**: `eva poetry status | authors | search | random`
- **API**: PoetryDB — `https://poetrydb.org` (keyless, no account)
- **Requires**: Eva `>=1.1.0`; Python standard library only (`urllib`, `json`)
- **Data**: curated PoetryDB edition and database CC BY 4.0; poem texts public domain

## Install

```bash
eva plugins install poetry-desk --enable
```

The plugin works out of the box; PoetryDB is keyless and read-only.

## Tools

### `poetry_status`

No arguments and no network request. Reports the source, endpoints, limits,
settings, licence/attribution, corpus notes and caveats:

```json
{
  "ok": true,
  "provider": "PoetryDB",
  "source": "https://poetrydb.org",
  "keyless": true,
  "limits": {
    "authors_default_limit": 200,
    "authors_max_limit": 200,
    "search_default_limit": 20,
    "search_max_limit": 50,
    "random_min_count": 1,
    "random_max_count": 10
  },
  "live_verified": "2027-01-02"
}
```

### `poetry_authors`

| Argument | Type | Notes |
|---|---|---|
| `query` | string, optional | Case-insensitive substring filter on author names (e.g. `Dickinson`) |
| `limit` | int, optional | 1–200; default 200 |

Calls `GET https://poetrydb.org/author` (one request), filters and sorts locally.
Returns `{ok, provider, query, limit, count, total, authors, attribution}`;
`total` is matches before the limit, `count` is returned.

### `poetry_search`

| Argument | Type | Notes |
|---|---|---|
| `author` | string, optional | Author name or substring, case-insensitive |
| `title` | string, optional | Title or substring, case-insensitive |
| `text` | string, optional | **Single word**, matched whole-word in poem lines |
| `limit` | int, optional | 1–50; defaults to the `default_search_limit` setting (20) |

At least one of `author`, `title`, `text` is required. Author + title combine as
an AND (poems matching both). Text uses PoetryDB's `:word` whole-word mode;
multi-word text is rejected because plain `/lines/<term>` substring queries
answered HTTP 503 in live probes on 2027-01-02.

One HTTPS GET, built from PoetryDB's field syntax:

```
https://poetrydb.org/author,title,lines,poemcount/<terms>;...;<limit>/title,author,lines,linecount
```

Returns `{ok, provider, query: {author, title, text}, text_mode, limit, count,
limit_reached, poems, source_url, attribution}`. Each poem is normalized to:

```json
{"title": "Ozymandias", "author": "Percy Bysshe Shelley", "lines": ["..."], "linecount": 14}
```

- `lines[]` is plain text; empty strings mark stanza/section breaks.
- `linecount` excludes empty lines. PoetryDB sometimes sends it as a string
  (`"14"`) or an int (`14`); the plugin normalizes it to int.
- A missing match (`{"status": "404", "reason": "Not found"}` with HTTP 200)
  returns `ok: true` with `count: 0` and `poems: []`.

### `poetry_random`

| Argument | Type | Notes |
|---|---|---|
| `count` | int, optional | 1–10; default 1 |

Calls `GET https://poetrydb.org/random/{count}` (one request). Returns
`{ok, provider, requested, count, poems, source_url, attribution}` with the same
normalized poem shape. The plugin caps `count` at 10 even though `/random/20`
answered HTTP 200 on 2027-01-02 (`/random/50` answered HTTP 503).

## CLI

```bash
eva poetry status [--json]
eva poetry authors [--query TEXT] [--limit N] [--json]
eva poetry search [--author TEXT] [--title TEXT] [--text WORD] [--limit N] [--json]
eva poetry random [--count N] [--json]
```

Errors print `✗ <message>` and exit with status 1.

## Data source and disclosure

- **Source**: PoetryDB — <https://poetrydb.org> · docs <https://poetrydb.org/index.html>
  · reference <https://github.com/thundercomb/poetrydb/blob/main/README.md>.
- **Endpoints used**: `/author`, combined `author`/`title`/`lines`/`poemcount`
  queries with `title,author,lines,linecount` output fields, and `/random/{count}`.
- **Network**: only `https://poetrydb.org` over HTTPS; standard-library `urllib`
  with a descriptive User-Agent, per-request timeout (default 20 s, 5–120) and a
  4 MiB response cap. No API key, no telemetry, no subprocesses, no files written.
- **Licence**: PoetryDB data is CC BY 4.0 (see `DATA_LICENSE.md` upstream); poem
  texts are public domain (Project Gutenberg and similar archives). Attribution:
  *Poetry data from PoetryDB (https://poetrydb.org), licensed under CC BY 4.0.*
- **Corpus caveats**: 129 authors on 2027-01-02 — a small curated corpus of
  classic, mostly English-language poetry with uneven coverage and standardized
  titles. Texts are plain text without scholarly apparatus; verify quotations
  against a print or scholarly source.

### Live verification (2027-01-02)

- `GET /author` → HTTP 200, `{"authors": [...]}` with 129 names.
- `GET /author/Emily%20Dickinson/title,linecount` → HTTP 200 list of poems.
- `GET /author,poemcount/Emily%20Dickinson;3/title,author,lines,linecount` →
  HTTP 200, 3 full poems.
- `GET /title,poemcount/Ozymandias;2/title,author,lines,linecount` → HTTP 200.
- `GET /lines,poemcount/moon:word;2/title,author,lines,linecount` → HTTP 200;
  plain `GET /lines/moon` and `/lines/starting` answered HTTP 503.
- `GET /author,title/Shakespeare;Sonnet/title,author,linecount` → HTTP 200,
  154 poems (intersection).
- `GET /random/1`, `/random/10`, `/random/20` → HTTP 200; `/random/50` → HTTP 503;
  `/random/0` and non-numeric counts → HTTP 200 `{"status":"404"}` envelope.
- Missing author/title → HTTP 200 `{"status":"404","reason":"Not found"}`.

## Settings

| Key | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 20 | Per-request timeout (5–120 s) |
| `default_search_limit` | int | 20 | Poems returned when `poetry_search` omits `limit` (1–50) |

Set with `eva config set --force plugins.entries.poetry-desk.settings.<key> <value>`.

## Tests

```bash
cd /srv/eva-agent
timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project \
  --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/poetry-desk/tests -q
```

Tests are fully offline: they inject a fake fetcher and monkeypatch
`urllib.request.urlopen`; no network is used.

## Platform notes

Pure Python standard library; runs on NetBSD, FreeBSD/Linux/macOS and Windows.
No platform-specific code. Network access to `poetrydb.org` is required for
`poetry_authors`, `poetry_search` and `poetry_random`; `poetry_status` works offline.
