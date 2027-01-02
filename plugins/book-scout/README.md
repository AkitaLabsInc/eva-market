# book-scout

Eva plugin `book-scout` — book discovery across [Open Library](https://openlibrary.org)
and [Project Gutenberg](https://www.gutenberg.org) (via the
[Gutendex](https://gutendex.com) JSON API), keyless, with **no API key**.

## Install

```bash
eva plugins install book-scout --enable
# or from a checkout:
eva plugins validate /srv/eva-market/plugins/book-scout --require-sdk
```

Requires Eva `>=1.1.0`. No Python dependencies beyond the standard library and
`hermes_sdk`; no API key, account or settings are required.

## Tools (toolset `book-scout`)

| Tool | Arguments | Returns |
|---|---|---|
| `book_status` | none | `{ok, plugin, version, keyless, sources, limits, settings, timeout_seconds, attribution, caveats, notes}` — endpoints, limits, timeout, attribution notes; no network |
| `book_search` | `query`, optional `limit` (1–25), optional `source` (`all` default, `openlibrary`, `gutenberg`) | `{ok, query, source, limit, count, counts, returned, results, partial, errors, attribution}` |
| `book_detail` | `id` (Open Library work key or Gutenberg number), optional `source` hint | Normalized detail record (below); `ToolError` `reason: "invalid_id"` / `"not_found"` on failure |
| `book_author` | `author_id` **or** `query` (exactly one), optional `limit`, optional `include_works` | Open Library author profile or author search results |

`book_search` uses the plugin setting `default_search_limit` (default 10) when
`limit` is omitted.

### Normalized search result

```json
{
  "source": "openlibrary",
  "id": "/works/OL893414W",
  "key": "/works/OL893414W",
  "title": "Dune",
  "authors": ["Frank Herbert"],
  "year": 1965,
  "isbn": ["0575068566", "9780340960196", "059309932X", "0441010628", "9606232239"],
  "isbn_total": 8,
  "subjects": ["Dune (Imaginary place)", "Fiction", "Science fiction", "…"],
  "subjects_total": 21,
  "language": "eng",
  "languages": ["eng", "fre", "ger"],
  "cover_url": "https://covers.openlibrary.org/b/id/11481354-M.jpg",
  "read_url": "https://archive.org/details/dune0000herb",
  "editions": 156,
  "source_url": "https://openlibrary.org/works/OL893414W"
}
```

- Every result carries the same keys. For Gutendex results: `id`/`key` are the
  ebook number as a string (`"1342"`), `year` is `null` (Gutendex has no publish
  year), `isbn` is `[]`/`isbn_total: 0`, `editions` is `null`, `source_url` is
  `https://www.gutenberg.org/ebooks/{id}`, and `read_url` is the best format link
  (HTML → EPUB → plain text) from Gutendex `formats`; `cover_url` is the
  `image/jpeg` format URL when present.
- Open Library `isbn` and `subjects` are capped at 5 in search results;
  `isbn_total` / `subjects_total` report the upstream counts. `read_url` uses
  the first Internet Archive scan id (`ia`) that is not an `isbn_…` placeholder;
  access to that item depends on its lending status.
- `language` is the first upstream language code and `languages` the full list.
  Open Library uses MARC 3-letter codes (`eng`, `fre`, …); Gutendex uses ISO
  639-1 (`en`, `fr`, …).
- Under `source: "all"` (the default) both sources are queried and their results
  are interleaved round-robin, then capped to `limit`. If one source fails, the
  other's results are returned with `partial: true` and an `errors` entry
  (`{source, reason, message}`); if both fail, a `ToolError` is returned.
- `count` is the sum of the upstream totals in `counts`; the two sources are not
  de-duplicated against each other.

### Open Library detail (`book_detail` with a `/works/OL…W` key)

Reads the work JSON, its editions (`/editions.json?limit=10`, `size` = total
editions) and resolves up to 3 author records (extra author records are kept as
keys in `authors_detail` with `name: null`). Returns:

`{source, id, key, title, authors, authors_detail, authors_total,
first_publish_year, description, description_truncated, description_chars,
subjects, subjects_total, publishers, publishers_total, isbn, isbn_total,
edition_count, editions, language, languages, cover_url, read_url, links,
links_total, source_url, attribution}`.

- `description` is truncated at 1200 characters with `description_truncated` and
  `description_chars` (original length). Upstream descriptions may be a string
  or an Open Library typed object (`{type, value}`); both are handled.
- `first_publish_year`: Open Library's work records sampled live on 2027-01-02
  had no `first_publish_year` field (search hits do), so it is the work value if
  present, otherwise the earliest 4-digit year parsed from the sampled edition
  `publish_date` values — a lower bound over that sample, not a guaranteed first
  edition.
- `publishers` (top 5), `isbn` (top 10) and `editions` (top 5 of the 10 fetched)
  are capped; `publishers_total`, `isbn_total` and `edition_count` disclose the
  totals. `links` is capped at 5 with `links_total`. `subjects` is capped at 15
  with `subjects_total`.
- `authors` contains resolved names; `authors_detail` is
  `[{key, name, birth_date, death_date}]` (author lookup failures leave `name`
  null but keep the key). `authors_total` is the number of author references on
  the work.
- `languages` is derived from the sampled editions' `languages` keys (e.g.
  `/languages/eng` → `eng`); `read_url` is `null` (work JSON carries no Internet
  Archive id — search hits do).

### Gutendex detail (`book_detail` with a numeric id)

Returns `{source, id, key, title, authors, authors_detail, description,
description_truncated, description_chars, summaries_total, subjects,
subjects_total, bookshelves, bookshelves_total, translators, formats,
cover_url, read_url, copyright, media_type, download_count, editions,
source_url, attribution}`.

- `description` is the first `summaries` entry, truncated at 1200 chars with
  disclosure. `formats` is the full MIME → URL map from Gutendex.
- `read_url` prefers `text/html`, then `application/epub+zip`, then plain text.
- `editions` is `null` — Gutendex has no edition/concept of editions.

### `book_author`

- With `author_id` (`/authors/OL79034A` or `OL79034A`): fetch the author JSON
  and, unless `include_works: false`, the top works
  (`/authors/{id}/works.json?limit=10` by default). Returns `{source, id, key,
  name, personal_name, role, bio, bio_truncated, bio_chars, birth_date,
  death_date, alternate_names, alternate_names_total, photo_url, links,
  links_total, work_count, works_top, source_url, attribution}`. `role` is Open
  Library's author `title` field (e.g. `novelist`). Bio is truncated at 1200
  chars. `photo_url` is set only when the author record lists a positive photo
  id; `work_count` is the works payload `size` and `works_top` lists up to 10
  `{key, id, title}` entries by default (`limit` sets the cap, max 25).
- With `query`: search `/search/authors.json?q=&limit=` and returns `{ok, query,
  limit, count, returned, results, attribution}`; each result is `{source, id,
  key, name, birth_date, death_date, top_subjects, top_work, work_count,
  photo_url, source_url}`.
- Exactly one of `author_id` / `query` is required; otherwise a `ToolError` with
  `reason: "invalid_request"` is returned.

## CLI

```text
eva book status [--json]
eva book search QUERY [--source all|openlibrary|gutenberg] [--limit N] [--json]
eva book detail ID [--source openlibrary|gutenberg] [--json]
eva book author [AUTHOR_ID] [--query NAME] [--limit N] [--no-works] [--json]
```

CLI failures exit `1` with an `✗ …` message; success exits `0`. `eva book`
prints usage. `--limit` above 25 is clamped to 25.

## Data sources and endpoint notes (verified live 2027-01-02)

- **Open Library search**: `GET https://openlibrary.org/search.json?q=&limit=&fields=key,title,author_name,first_publish_year,isbn,cover_i,publisher,subject,language,edition_count,ia`
  returned HTTP 200 `{numFound, num_found, start, docs: [...]}`; each doc
  carries the requested fields (e.g. `key: "/works/OL893414W"`, `author_name`,
  `isbn` list, `cover_i`, `subject` list, `language` list, `ia` list).
- **Open Library work and editions**:
  `GET https://openlibrary.org/works/OL893414W.json` returned `{key, title,
  authors: [{author: {key}}], description, subjects, covers, links, …}`.
  `GET https://openlibrary.org/works/OL893414W/editions.json?limit=10` returned
  `{entries: [...], size: 156, links: {...}}`; each entry carries `key`,
  `publishers`, `publish_date`, `number_of_pages`, `isbn_13`, `isbn_10`,
  `covers`, `languages`.
- **Open Library authors**: `GET https://openlibrary.org/authors/OL79034A.json`
  returned `{key, name, bio, birth_date, death_date, photos, links, …}`;
  `GET .../authors/OL79034A/works.json?limit=10` returned `{entries, size,
  links}`; `GET https://openlibrary.org/search/authors.json?q=frank+herbert&limit=3`
  returned `{numFound, docs: [{key: "OL79034A", name, top_subjects, top_work,
  work_count, _root_: "/authors/OL79034A"}]}`.
- **Covers**: `https://covers.openlibrary.org/b/id/11481354-M.jpg` and
  `https://covers.openlibrary.org/a/olid/OL79034A-M.jpg` both returned HTTP 200
  `image/jpeg`. These URLs are returned as data and never fetched by the plugin.
- **Gutendex search**: `GET https://gutendex.com/books/?search=pride&languages=en&page=1`
  returned `{count, next, previous, results: [...]}`; `GET
  https://gutendex.com/books/1342/` returned one book `{id, title, authors,
  summaries, editors, translators, subjects, bookshelves, languages, copyright,
  media_type, formats, download_count}`.
- Gutendex's canonical paths carry a trailing slash: `/books` answered HTTP 301
  to `/books/` when probed. The plugin requests `/books/?search=…` and
  `/books/{id}/` directly, so no redirect is followed. Gutendex documents 32
  results per page (`results` is "0-32 book objects").
- **Gutendex latency caveat (observed 2027-01-02)**: uncached Gutendex requests
  were extremely slow — `?search=dune` took about 90 s and several searches timed
  out at 30–60 s, while some cached pages answered instantly. With the default
  15 s timeout, Gutendex calls can fail with `reason: "network"`; use
  `source: "openlibrary"` or retry. `source: "all"` degrades to Open Library with
  `partial: true`.
- No API key, account, telemetry, subprocesses or local files. Requests are
  HTTPS GET with User-Agent `Eva Book Scout/0.1 (contact@example.invalid)`, a
  per-request timeout (15 s default) and an 8 MiB response cap. Nothing is
  cached; every call goes live.

## Attribution, copyright and caveats

- **Open Library** is a community-edited catalogue run by the Internet Archive.
  Attribute "Open Library — https://openlibrary.org" (and link the work or
  author page) when presenting its records. Records can be incomplete,
  duplicated or wrong, and search totals are search-engine estimates. Open
  Library's API guidelines ask clients to identify themselves with a descriptive
  User-Agent and keep request rates modest (roughly 1 request/second
  unidentified, 3/second with a contact email); this plugin makes only the
  requests a single tool call needs and caches nothing.
- **Project Gutenberg** ebooks are public domain in the United States only;
  copyright laws vary by country. Check the ebook page before redistributing or
  reusing text. Gutendex is a third-party JSON API over the Project Gutenberg
  catalogue, not an official Project Gutenberg service — availability and
  latency vary. Gutendex queries here are filtered to English
  (`languages=en`), and its records carry no publish year, ISBN, publisher or
  edition count.
- Cover, read and source URLs are third-party links returned as data. The plugin
  never downloads covers or ebook files.

## Tests

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/book-scout/tests -q
```

Tests are fully offline: they inject a fake fetcher or monkeypatch
`urllib.request.urlopen` with captured live-shape fixtures.
