# wiki-desk

Eva plugin `wiki-desk` — keyless Wikipedia/Wikimedia public knowledge for Eva: article
summaries, search, on-this-day events and random articles. Toolset `wiki`; CLI
`eva wiki status|summary|search|today|random`. See `plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `wiki_status` | none | Endpoints, common languages, timeout, attribution notes and live-verification notes. No network. |
| `wiki_summary` | `title`, `lang?`, `resolve?` (default true), `include_html?` | Normalized summary `{title, description, extract, url, lang, type, pageid, thumbnail, attribution, resolved_from?, note?}`. Missing exact titles can fall back to search. Disambiguation pages return `type=disambiguation` with a note. |
| `wiki_search` | `query`, `lang?`, `limit?` (1-20, default 10) | `{count, total_hits, results: [{title, description, excerpt, url, pageid?}], source, request_url, attribution}`. |
| `wiki_on_this_day` | `month?`, `day?`, `lang?` | `{month, day, date, defaulted_to_today, count, events: [{year, text, pages: [{title, url}]}], source, request_url, attribution}`. Defaults to today (UTC). |
| `wiki_random` | `lang?` | Normalized random summary (`service=random`). |

Language codes default to `default_language` (`en`) and are validated against
`^[a-z-]{2,12}$`. Common languages: `en`, `fr`, `es`, `de`, `pt`, `nl`, `ht`. Any
matching Wikipedia language subdomain is accepted; on-this-day availability varies.

## CLI

```
eva wiki status [--json]
eva wiki summary <title> [--lang LANG] [--no-resolve] [--html] [--json]
eva wiki search <query> [--lang LANG] [--limit N] [--json]
eva wiki today [--month N] [--day N] [--lang LANG] [--json]
eva wiki random [--lang LANG] [--json]
```

Errors exit 1 with `✗ ...`.

## Endpoints (live-verified 2027-01-02 UTC)

- Summary: `https://{lang}.wikipedia.org/api/rest_v1/page/summary/{title}` (title
  URL-encoded with underscores). `api.wikimedia.org/core/v1/wikipedia/{lang}/page/{title}/summary`
  does not exist (404); the bare core page returns the full page, not a summary.
- Search: `https://{lang}.wikipedia.org/w/rest.php/v1/search/page?q=&limit=` primary;
  MediaWiki API `https://{lang}.wikipedia.org/w/api.php?action=query&list=search&srsearch=&format=json&srlimit=&utf8=1`
  fallback. Both answered 200; REST search can transiently return HTTP 500
  ("Search is currently too busy. Please try again later.") and falls back to `api.php`.
- On this day: `https://api.wikimedia.org/feed/v1/wikipedia/{lang}/onthisday/events/{MM}/{DD}`
  primary; `https://{lang}.wikipedia.org/api/rest_v1/feed/onthisday/events/{MM}/{DD}`
  fallback. Answered 200 for en, fr, de, es, pt, it, zh and ru; nl, ht and ja returned
  404 ("language not yet supported").
- Random: `https://{lang}.wikipedia.org/api/rest_v1/page/random/summary`.

Production code uses the Python standard library (`urllib`) only: HTTPS GETs with a
descriptive `User-Agent` (`EvaWikiDesk/0.1 (contact@example.invalid)`), per-request
timeout (default 20 s, 5-120) and a 4 MiB response cap. No keys, telemetry,
subprocesses or disk writes.

## Attribution and caveats

- Wikipedia text is **CC BY-SA 4.0** (https://creativecommons.org/licenses/by-sa/4.0/).
  Quote the source URL when reusing text; every result includes its article URL and
  attribution note.
- Wikipedia is a **tertiary source**. Use it for orientation and definitions, then
  verify important claims against primary sources.
- Disambiguation pages are returned, not hidden: check `type=disambiguation` and use
  `wiki_search` to pick a specific article.
- On-this-day feeds are not available for every language; unsupported languages return
  a `not_found` tool error with the feed's explanation.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/wiki-desk/tests -q
```
