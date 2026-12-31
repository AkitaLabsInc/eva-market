# Finance News

A finance breaking-news stream for Eva: reads public RSS 2.0, Atom and RDF (RSS 1.0)
feeds from official sources and user additions, matches them against a ticker/keyword
watchlist, deduplicates by canonical link and normalised title, and scores priority with
a small transparent rule set.

- **Tools** (toolset `finance_news`): `news_sources`, `news_watch`, `news_latest`,
  `news_search`, `news_symbol`, `news_poll`
- **CLI**: `eva finance-news sources | latest | watch | poll | schedule`
- **Cron**: `eva finance-news schedule --minutes 15` creates one Eva cron job
  (`finance-news-poll`) that polls and delivers an alert line; `--off` removes it.
- **Storage**: one SQLite file, `finance-news.sqlite3`, under the plugin data directory
  (`services.data_dir`). Nothing else is written.
- **No telemetry, no subprocesses, no API keys.** Stdlib only.

Not investment advice.

## Default feeds (verified live 2026-12-31 from the NetBSD host)

Every URL below was fetched with `curl` against the real host; only feeds that answered
with valid RSS/Atom that day are shipped. Priorities are re-checked on every fetch; a
feed that fails is reported in `news_poll.errors` and its source row's `last_status`,
and never stops the other feeds.

| Source | Kind | URL | Default | Verified |
| --- | --- | --- | --- | --- |
| Federal Reserve - Monetary Policy | `fed` | `https://www.federalreserve.gov/feeds/press_monetary.xml` | enabled | 200 RSS 2.0 |
| SEC - Press Releases | `sec` | `https://www.sec.gov/news/pressreleases.rss` | enabled | 200 RSS 2.0 |
| BLS - Latest Economic Indicators | `bls` | `https://www.bls.gov/feed/bls_latest.rss` | enabled | 200 RSS 2.0 |
| BEA - News Releases | `bea` | `https://www.bea.gov/rss/news.xml` | enabled | 200 RSS 2.0 |
| Federal Reserve - All Press Releases | `fed` | `https://www.federalreserve.gov/feeds/press_all.xml` | disabled | 200 RSS 2.0 |
| SEC - Litigation Releases | `sec` | `https://www.sec.gov/rss/litigation/litreleases.xml` | disabled | 200 RSS 2.0 |

Checked and **not** shipped:

- **US Treasury** `https://home.treasury.gov/rss/press.xml` → HTTP 404 (Treasury's current
  Hugo site exposes no RSS path; `/rss`, `/news/press-releases/feed`,
  `/rss/press-releases.xml` and `/news/rss.xml` all 404 too). The `treasury` kind remains
  available for a user-added Treasury feed if one returns.
- **SEC litigation (old paths)** `https://www.sec.gov/litigation/litreleases.rss` → 404;
  `https://www.sec.gov/litigation/litreleases.xml` → 404. The working endpoint is the
  `/rss/litigation/litreleases.xml` URL in the table above. SEC rate-limits bursts
  (`Request Rate Threshold Exceeded`) and wants an identifying User-Agent; the plugin
  sends `EvaFinanceNews/0.1 (finance-news Eva plugin; +https://github.com/AkitaLabsInc/eva-market)`.
- **BLS** answered 403 from Akamai during the first probes, 200 with the working RSS
  body at 21:25 UTC, then 403 again when probed repeatedly in a burst. It is shipped
  because it verified valid RSS from this host today; when Akamai refuses a request the
  poll records `The feed answered HTTP 403.` as that source's error and the other feeds
  continue.
- **Census** `https://www.census.gov/newsroom/press-releases.xml` → 200 valid RSS, but
  its kind list has no `census` value, so it is not registered by default. Add it as a
  user feed if wanted (`news_sources action=add url=... kind=user`).
- **BEA** `https://www.bea.gov/rss/news.xml` answers `301` to
  `https://apps.bea.gov/rss/rss.xml`; the plugin follows the redirect (re-running the
  public-host checks on the new URL). The feed carries about 50 entries reaching back to
  2017, so the first poll caches up to `max_items_per_source` of them and later polls
  only add new releases.

Notes on feed contents:

- The BLS feed is a single "Major Economic Indicators Latest Numbers" entry whose
  summary lists CPI, unemployment, payrolls and more; it updates in place, so its
  cached entry is seen once (dedupe by canonical link) until the link changes.
- SEC litigation's feed is stale (last entries 2023) — it is shipped disabled for that
  reason, still useful for law-enforcement headlines if enabled.
- Census entries have empty `<link/>`; those items dedupe by normalised title and show
  `link: ""`.
- Feeds without per-entry dates (some BEA entries) fall back to the poll time, so
  `published` is always a UTC ISO timestamp.

## Priority scoring

Scores are computed when items are read, from the item's title, summary, source kind and
the current watchlist (adding a watch term re-scores cached items immediately).

| Rule | Points |
| --- | --- |
| Official source tier (`fed`, `sec`, `treasury`, `bls`, `bea`) | +2 |
| Any watchlist term matches title or summary | +2 |
| Any breaking keyword matches the **title** | +1 |

- `priority` is `high` when the total is **3 or more**, otherwise `normal`.
- A watchlist hit adds +2 once however many terms match; a breaking hit adds +1 once
  however many keywords match. So: official + watch = 4 high; official + breaking = 3
  high; watch + breaking = 3 high; official alone = 2 normal; watch alone = 2 normal;
  breaking alone = 1 normal; a plain user-feed item = 0 normal.
- Breaking keywords (16, case-insensitive, whole word): `rate cut`, `rate hike`,
  `emergency`, `bankruptcy`, `halted`, `default`, `ipo`, `acquisition`, `merger`,
  `earnings`, `guidance`, `tariff`, `sanctions`, `cpi`, `payrolls`, `inflation`.
- Whole-word matching (`\w` boundaries) with an optional plural `s`/`es`: watching
  `tariff` finds "tariffs", `rate cut` finds "rate cuts", `NVDA` does not find "NVDAX".
  Multi-word terms match across any whitespace.
- `matched_watch` lists the matching watch terms in watchlist order, as entered.

## Dedupe

- An item's `id` is SHA-256 of its **canonical link** (else of `title:` + normalised
  title when a feed has no link). Canonical link = `https` scheme (http and https are
  treated as the same), lower-case host without `www.`, default port dropped, path
  without trailing slash, fragment dropped, `utm_*`/`fbclid`/`gclid`/`mc_*` query
  parameters dropped, remaining query sorted.
- Normalised title = Unicode NFKC, case-folded, non-alphanumerics collapsed to single
  spaces.
- An entry is skipped when **either** its canonical link **or** its normalised title is
  already cached, from any source. First seen wins. An item first cached without a link
  (Census) picks up the link if a later feed supplies the same title.
- Within one poll and across polls, a poll returns only items that were newly inserted
  in that run (never the same item twice), sorted newest `published` first.

## Watchlist

`news_watch` terms are tickers (`NVDA`), macro terms (`CPI`, `FOMC`, `payrolls`,
`tariff`, `rate cut`) or company names. Matching is case-insensitive and whole-word in
title + summary. Terms are stored as entered (whitespace collapsed, max 64 chars);
duplicates are skipped case-insensitively; removal is case-insensitive.

Optional `symbol_aliases` setting feeds `news_symbol`, e.g.
`NVDA=Nvidia, GPU; PCE=personal consumption`. `news_symbol("NVDA")` matches the ticker
plus its aliases (and a watch entry equal to the ticker).

## Tools

All tools return a JSON-serialisable dict on success and a tool error on invalid input.

### `news_sources(action, url?, name?, kind?)`

`action`: `list` (default) | `add` | `remove` | `enable` | `disable`.
`kind`: `fed` | `sec` | `treasury` | `bls` | `bea` | `user` (default `user`).
`remove`/`enable`/`disable` accept `url`, `name`, a unique part of a name, or an id.

- `list` → `{sources: [{id, name, url, kind, enabled, last_polled_at, last_status, last_error}], count}`
- `add` → `{action: "add", source: {...}}`
- `enable`/`disable` → `{action, source: {...}}`
- `remove` → `{action: "remove", removed: {...}}`

Adding validates the URL: public HTTP(S) only, ports 80/443, no credentials, no
`localhost`/`.local`/`.internal`, no private or loopback IPs; duplicate URLs, duplicate
names and unknown kinds are refused. Default feeds are seeded once on first use;
removing all of them does not re-seed.

### `news_watch(action, keywords_or_tickers)`

`action`: `list` (default) | `add` | `remove`. `keywords_or_tickers` is a list (each
element one whole term) or a comma/newline-separated string.

- `list` → `{watch: [...], count}`
- `add` → `{action: "add", added: [...], skipped: [...], watch, count}`
- `remove` → `{action: "remove", removed: [...], missing: [...], watch, count}`

### `news_latest(limit=20, source?)`

Recent items across **enabled** sources, newest first (`published`, then first seen).
`source` limits by name, kind (`fed`/`sec`/...), id, or unique name part; `limit` 1-100.

→ `{items: [...], count}`; each item:

```json
{
  "id": "64-hex sha256",
  "title": "Federal Reserve issues FOMC statement",
  "link": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm",
  "source": "Federal Reserve - Monetary Policy",
  "source_kind": "fed",
  "published": "2026-12-09T19:00:00Z",
  "summary": "Plain text, HTML stripped, at most summary_chars characters (… marks a cut).",
  "matched_watch": ["rate cut"],
  "priority": "high"
}
```

### `news_search(query, days=7, limit=20)`

Case-insensitive substring search over cached titles and summaries published within the
last `days` days, newest first. Does not fetch. → `{query, days, items, count}`.

### `news_symbol(ticker, days=7)`

Cached items from the last `days` days matching the ticker or its aliases (whole word,
case-insensitive, title + summary). → `{ticker, aliases: [...], days, items, count}`.

### `news_poll(since_cursor?, deliver_text=False)`

Fetches every enabled feed, ingests unseen items (dedupe as above), records each
source's `last_status`/`last_error`, and returns items first seen after the cursor,
newest first.

- **Cursor semantics**: the cursor is the UTC time a poll *finished*. With no
  `since_cursor`, the stored `last_poll_cursor` is used (and advanced); on a brand-new
  database all just-fetched items are returned. Passing an explicit ISO cursor returns
  items first seen after that instant (and also advances the stored cursor). Because
  dedupe inserts an item only once and the cursor is taken after ingest, consecutive
  polls never repeat an item. The stored cursor is monotonic: a future cursor cannot
  rewind it.
- `items` contains **all** new items with the `news_latest` item shape.
- `errors` lists `{source, url, error}` for feeds that failed this run (the others still
  run). A feed that returns HTML, broken XML, a huge body, a private redirect or an
  HTTP error never raises out of the tool.
- With `deliver_text=true` the result adds `text`: a compact alert block (header plus one
  line per item, capped at 15 lines) containing only **high-priority** items when the
  `watch_only` setting is true (default), or every new item when false. `text` is `""`
  when there is nothing to alert.
- → `{cursor, new, high, sources_polled, errors, items, text?}`

## CLI

```bash
eva finance-news sources                 # feeds, enabled state, last poll status
eva finance-news latest --limit 10       # cached items, newest first; --source NAME|KIND|ID
eva finance-news watch                   # list the watchlist
eva finance-news watch --add NVDA --add CPI
eva finance-news watch --remove CPI
eva finance-news poll                    # fetch now, print new items and source errors
eva finance-news schedule --minutes 15   # create/replace the Eva cron poll job
eva finance-news schedule --off          # remove it
```

`sources`, `latest`, `watch` and `poll` render times in the `timezone` setting (default
`America/New_York`); stored values are always UTC.

### Cron

`eva finance-news schedule --minutes N` (1-1440; default `poll_interval_minutes`)
creates one cron job named `finance-news-poll` through the SDK cron service
(`services.cron.create`, interval `Nm`) and removes any previous job of the same name.
`deliver` passes the plugin setting of that name (empty → Eva's default for the job).
The prompt tells the scheduled agent to call `news_poll(deliver_text=true)` with no
cursor and reply with the returned text unchanged (or the "no new items" line when it is
empty). Like Agenda, a `PermissionError` (a cron run with
`cron.allow_agent_scheduling` off) is reported as
`not scheduled: this is a cron run and cron.allow_agent_scheduling is off`; a missing or
unresponsive cron service is reported as `not scheduled: Eva's cron service did not
confirm it`. The new job is created before old ones are removed, so a refusal leaves any
existing schedule intact.

## Settings (`plugin.yaml` `config_schema`)

| Key | Default | Meaning |
| --- | --- | --- |
| `poll_interval_minutes` | `15` | Default for `schedule` (1-1440). |
| `max_items_per_source` | `50` | Newest entries kept per feed per poll (1-200). |
| `summary_chars` | `400` | HTML-stripped summary limit per item (20-4000). |
| `watch_only` | `true` | Alert `text` lists only high-priority items. |
| `timezone` | `America/New_York` | IANA zone for CLI/alert display; storage stays UTC. |
| `deliver` | `""` | Cron `--deliver` target for the scheduled job. |
| `symbol_aliases` | `""` | Optional aliases for `news_symbol`: `NVDA=Nvidia, GPU; PCE=personal consumption`. |

Set with `eva config set --force plugins.entries.finance-news.settings.<key> <value>`
(or `eva plugins config finance-news`). Booleans accept `true/false/1/0/yes/no/on/off`.

## Network and disclosure

- Fetches only the public RSS/Atom/RDF feed URLs in the registry, directly from their
  hosts: by default `www.federalreserve.gov`, `www.sec.gov`, `www.bls.gov`,
  `www.bea.gov`; any host the user adds via `news_sources add`. No API keys, no OAuth,
  no proxying through Eva.
- Guards per request: `http`/`https` only on ports 80/443, no URL credentials, host
  must resolve **only** to public addresses (checked before every request and on every
  redirect), at most 5 redirects, 20 s timeout, 2 MB body cap compressed and
  decompressed, at most 2 gzip layers with bounded decompression. `User-Agent`:
  `EvaFinanceNews/0.1 (finance-news Eva plugin; +https://github.com/AkitaLabsInc/eva-market)`.
- Parsing is tolerant of BOMs, illegal control bytes, namespaces, HTML entities and
  malformed XML; non-feed bodies become a per-source error, not a crash. Titles and
  summaries are displayed as published (HTML stripped, whitespace collapsed, summaries
  truncated) — never rewritten by a model.
- Only public feed metadata is stored; no credentials, no browsing history, no
  telemetry, no subprocesses, no writes outside `services.data_dir`.

## Layout

```
__init__.py     SDK surface: 6 tools, 6 CLI commands, settings, poll orchestration
news.py         fetching guards, RSS/Atom/RDF parser, canonicalisation, scoring
store.py        SQLite schema and queries (sources, watch, items, meta/cursor)
tests/          offline pytest suite with trimmed real-feed fixtures
```

## Tests and validation

```bash
# offline suite (64 tests; HTTP stubbed, fixtures under tests/fixtures)
cd /srv/eva-agent && uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/finance-news/tests -q

eva plugins manifest /srv/eva-market/plugins/finance-news --check
eva plugins validate /srv/eva-market/plugins/finance-news --require-sdk
eva plugins doctor /srv/eva-market/plugins/finance-news
```

Fixtures are trimmed copies of feeds captured on 2026-12-31 (first 1-2 entries each):
`fed_monetary.xml`, `sec_press.xml`, `bls_latest.xml`, `bea_news.xml`,
`census_press.xml`, `sec_litigation.xml`, plus synthetic `atom_example.xml`,
`rdf_example.xml` and `broken.xml`.

## License

MIT © Akita Labs. Original code; no upstream project.
