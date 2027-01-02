# Calibre Library for Eva

`calibre-library` lets Eva search the calibre libraries already on this
machine and read books from them as text. It works directly with the files
calibre leaves behind — a `metadata.db` SQLite database and one folder per
book beside it — so calibre itself does not need to be installed or running,
and nothing here needs a network connection.

Typical questions it answers: which books in my library match these words,
what does calibre record about a particular book, and what does a passage or
chapter of an EPUB or TXT book say?

The plugin is part of Eva Market and uses only the Python standard library.
It is not affiliated with calibre or its author.

## The three tools

All three tools belong to the `calibre_library` toolset and are offered to
the model only while at least one library path is configured.

### `calibre_search`

Find books by words and/or filters.

- `query` — every word must be found somewhere in searchable metadata: the
  title, any author, the series, any tag, the publisher, or any identifier
  value (ISBN, archive id, and so on). Words are matched independently, so
  different words may match different fields of the same book. Descriptions
  and full text are *not* searched.
- Matching folds case and accents, so an unaccented query finds accented
  catalogue entries, and vice versa.
- `author` / `series` — keep books whose author or series name contains the
  given text (also accent- and case-insensitive).
- `tag` — keep books carrying exactly this tag (folded comparison).
- `format` — keep books that have a file in this format (case-insensitive).
- `language` — keep books in this language code as calibre stores it
  (case-insensitive), for example `eng` or `deu`.
- `library` — restrict the search to one configured library. The default is
  every configured library, with results interleaved round-robin so one
  library cannot crowd out the others.
- `sort` — `relevance` (default: titles starting with the full query first,
  then titles containing it, then the rest), `title` (by calibre's sort
  title), `added` (newest first), or `published` (newest first).
- `limit` — maximum results, 1–50, default 10.

Each result carries the library id, `book_id`, title, authors, series and
series position where present, tags, file formats, languages, publication
date (`YYYY-MM-DD`), and rating in stars. The response also reports a
per-library `matches` count and, when anything was unusable, an
`unavailable` list naming each problem (see *Configure* and *Disclosure*).

### `calibre_book`

Everything calibre records about one book, selected by `book_id` and, when
several libraries are configured, `library`:

- the summary fields above, plus publisher when recorded;
- `identifiers` as a type-to-value map when present;
- `added` date when present;
- `description` — the calibre comment converted to plain text (markup
  removed, lists shown with `-`), when a comment exists;
- `files` — one entry per stored file, ordered by format, with its format,
  uncompressed size, whether `calibre_read` can read it, its path inside the
  library and whether it is actually present on disk. A file that points
  outside the library, or that the read policy refuses, is reported under
  `problem` instead of a path;
- `has_cover` — whether calibre recorded a cover.

### `calibre_read`

The text of one book, selected by `book_id`, optional `library`, optional
`format`, and an optional character `offset` (default 0).

- Format choice: the requested format if given, otherwise EPUB when the
  book has one, otherwise TXT. Anything else (PDF, MOBI, AZW3, CBR, …) is
  declined with a message naming the formats the book does have.
- EPUB text follows the package's spine order. Headings are prefixed with
  `#` characters by level (for example `# Chapter One`), list items with
  `-`, and scripts and styles are dropped. The first chunk also includes a
  `chapters` list giving each document's character offset and a title (its
  first heading, or the start of its first line), so later chunks can be
  jumped to directly. Spine documents that are not HTML are skipped and
  counted in `skipped_documents`.
- TXT text is decoded as UTF-8 (a leading byte-order mark is accepted) when
  the file is valid UTF-8, otherwise as Windows-1252; the result says which
  in `encoding`. Line endings are normalised to `\n`.
- The `max_chars` setting caps how much text one call returns. Continue
  with the returned `next_offset` until it is `null`; the chunks join back
  together exactly, and `total_chars` gives the book's full length.

Expected failures — a badly typed argument, an unknown library or book, a
missing or unreadable file, invalid settings — come back as Eva `ToolError`
values with a readable message. Problems that argument validation can catch
before the tool runs (a missing `book_id`, a non-string `query`, and so on)
are refused by Eva's schema layer instead. Extra unknown arguments are
ignored.

## Install

```bash
eva plugins install calibre-library --enable
```

Plugins install per profile; add `-p <profile>` for a non-default profile.
The toolset switches on with the plugin and can be turned off again with
`eva tools disable calibre_library`.

There are no dependencies to install and no environment variables to set:
the implementation uses only `sqlite3`, `zipfile`,
`xml.etree.ElementTree`, `html.parser`, and friends from the standard
library, so it runs the same on NetBSD, FreeBSD, Linux, macOS, and Windows.

Local development:

```bash
eva plugins manifest /path/to/calibre-library
eva plugins validate /path/to/calibre-library --require-sdk
eva plugins doctor /path/to/calibre-library
```

## Configure

Point `paths` at each calibre library folder — the folder calibre created
that contains `metadata.db`:

```bash
eva config set --force plugins.entries.calibre-library.settings.paths \
  '["~/My Library", "/data/books/Second Library"]'
eva config set --force plugins.entries.calibre-library.settings.max_chars 12000
```

or in `config.yaml`:

```yaml
plugins:
  entries:
    calibre-library:
      settings:
        paths:                    # folders holding a metadata.db
          - "~/My Library"
          - /data/books/Second Library
        max_chars: 12000          # text characters per calibre_read call
```

| Setting | Default | Meaning |
|---|---|---|
| `paths` | `[]` | Calibre library folders. A single string is also accepted. |
| `max_chars` | `12000` | Characters of book text per `calibre_read` call; must be an integer from 1000 to 100000. |

A library's id is derived from its folder name: runs of characters other
than letters, digits, `.`, `_` and `-` become `_`, so a folder called
`My Library` has the id `My_Library`. Search results always say which
library a book came from; with exactly one configured library the `library`
argument may be left out everywhere.

Folders without a `metadata.db`, and folders whose derived id duplicates an
earlier library, are skipped and named in search results under
`unavailable`; the remaining libraries still answer. Nothing is cached
between calls, so changing `paths` takes effect immediately and one
profile's libraries never leak into another profile's answers.

Invalid settings (for example a non-list `paths`, or `max_chars` out of
range) hide the tools and, when a tool is called anyway, produce a clear
error instead of a crash.

## Disclosure: what the plugin touches

- **Files read.** For each configured library it opens that folder's
  `metadata.db`. For `calibre_read` it additionally opens the single book
  file asked for. Nothing else on disk is touched.
- **Read-policy checks.** Before opening a library folder, its database, or
  a book file, the plugin asks Eva's read policy
  (`services.policy.check_read`) about the resolved absolute path. A refusal
  — or a policy check that itself errors — blocks the read. In search the
  library appears under `unavailable`; in `calibre_book`/`calibre_read` the
  call returns an error (or, for one file entry, a `problem`).
- **Nothing is written.** `metadata.db` is opened read-only
  (`mode=ro`) for the duration of one call and closed afterwards. Calibre
  databases normally use rollback-journal mode, where a read-only open
  creates nothing. For a WAL-mode database a plain read-only open would need
  to write shared-memory files, so the plugin opens it immutably instead —
  and refuses while a non-empty `metadata.db-wal` shows uncheckpointed
  changes, rather than risk reading a half-updated catalogue. The test
  suite verifies the open modes, that every connection closes, and that no
  fixture file changes.
- **EPUB archives are read in place.** Members are decompressed in memory
  only; nothing is extracted to disk. Only documents named by the EPUB
  package (container → package document → manifest/spine) are read. A
  package document or container declaring a `DOCTYPE` or entities is
  refused, as are oversized members: no single member may unpack beyond
  32 MB, the whole book's text beyond 128 MB, and a TXT file beyond 64 MB.
- **Paths cannot escape.** A book file is opened only when its resolved
  path lies inside its library folder; calibre path data containing `..`
  that leads outside is reported, never followed.
- **No network, no credentials, no subprocesses, no background work.**
- **Content returned.** Book text, descriptions, and catalogue metadata are
  returned to the model as stored (with HTML reduced to plain text). The
  library exists on the user's machine and its contents are the user's.

## Limits and conventions

- Readable as text: EPUB and TXT only. Other formats are listed by
  `calibre_book` but declined by `calibre_read`.
- Search covers title, authors, series, tags, publisher, and identifiers —
  not descriptions or book full text.
- Calibre custom columns are not surfaced.
- Covers are not returned; `has_cover` only reports whether one exists.
- Calibre's "no date" value (year 0101) is omitted rather than shown.
- An unparseable or empty series position is omitted.
- Ratings are converted from calibre's 0–10 half-star storage to stars.
- EPUB spine documents that are not HTML (SVG pages, images, …) are skipped
  and counted; empty HTML documents contribute no text.
- Chapter index entries are capped at 300 per book.

## Tests

The offline suite drives the tools through Eva's `TestHost` with fake
services and a fake read policy. It builds its own throwaway calibre
libraries in a temporary directory — a `metadata.db` using calibre's table
and column names, plus real EPUB and TXT files written by the test — so no
calibre installation, network access, or real books are involved. The
fixtures use invented titles and values shaped like a real library's, and
include the cases that must be refused: a book folder escaping the library,
an EPUB declaring entities, an oversized zip member, a corrupt zip, and a
WAL library with pending changes. Coverage includes search matching and
filters, sorting, paging, EPUB/TXT decoding, read-only connections, the
read-policy guard, socket refusal, and settings validation.

```bash
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/calibre-library/tests -q
```

Two optional tests run against real material when their environment
variables are set: `CALIBRE_LIBRARY_REAL` (library folders separated like
`PATH`) checks that every listed book shows, every recorded file exists,
every EPUB/TXT reads end to end, and no library file changes;
`CALIBRE_REAL_EPUBS` (a folder of `.epub` files) runs the EPUB reader over
each file and checks the chapter offsets.

```bash
CALIBRE_LIBRARY_REAL="$HOME/My Library" uv run --with pytest --no-project python -m pytest /path/to/calibre-library/tests -q -k real_calibre -s
CALIBRE_REAL_EPUBS=~/epubs uv run --with pytest --no-project python -m pytest /path/to/calibre-library/tests -q -k real_epub -s
```

## Licence

MIT — see [LICENSE](LICENSE).
