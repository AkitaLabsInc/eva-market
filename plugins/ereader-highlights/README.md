# E-Reader Highlights for Eva

Read the **highlights, notes and bookmarks you made on an e-reader**, offline and read-only:

- a Kindle's `My Clippings.txt`;
- [KOReader](https://koreader.rocks/)'s book sidecars (`<book>.sdr/metadata.<ext>.lua`), on any
  device KOReader runs on: Kobo, PocketBook, Kindle, Android, Linux.

Useful for questions like *"what did I highlight about habits?"*, *"show my notes on Thinking in
Systems"*, *"what was I reading last March?"*, or *"which books did I rate 4 or more?"*.

Adapted from [nftpoetrist/hermes-ereader-highlights](https://github.com/nftpoetrist/hermes-ereader-highlights)
(MIT, © nftpoetrist) as a first-party Eva SDK plugin maintained by Akita Labs. The tools keep their
original names, `ereader_highlights` toolset, results and error messages; the legacy `register(ctx)`
entry point became an SDK `Plugin()` with three `@plugin.tool` handlers, the settings moved to
`config_schema` read through `services.settings`, and every configured source path is now checked
against Eva's read policy (`services.policy.check_read`) before it is opened.

This plugin is not affiliated with Amazon or with the KOReader project. It reads both formats with
Python's standard library, following the rules below. KOReader's sidecars are Lua files; the plugin
reads them with its own parser for Lua's data syntax and never runs them.

## Tools

Three tools in the `ereader_highlights` toolset:

| Tool | What it does |
|---|---|
| `highlights_books` | Lists the books with highlights, notes or bookmarks, newest first. Each gives its id, title, authors and source (kindle or koreader), how many highlights, notes and bookmarks it has, and when the last was added. KOReader books also give the reading status, rating, progress and series. `query` keeps books whose title or authors contain all its words; `source` and `status` filter. |
| `highlights_search` | Searches the highlighted text, notes and chapter names across all books, newest first. Every word must appear; case and accents are ignored. Filters: `book`, `author`, `kind` (highlight, note, bookmark), `color` (KOReader) and dates (`since`, `until`). |
| `highlights_book` | One book's highlights, notes and bookmarks in reading order. It also gives the book's details: the file read, and for KOReader the status, rating, review, progress, pages, series and the document's path on the device. |

Each highlight comes with:

- its text and your note;
- the chapter (KOReader);
- the page, and the Kindle location;
- when it was added (and, in KOReader, last edited);
- its style (highlight, underline, strikethrough, inverted) and color (KOReader).

A book can be named by its id or its title. A whole title wins over titles that only contain it.

The tools are offered to the model only while at least one source is configured, and the results
are paged with `limit` (1–200, default 50) and `offset` (`next_offset` when there is more).
Successful calls return the structured result the original plugin returned as JSON; expected
failures (no sources configured, unknown book, bad date, bad filter value, a source refused by
Eva's read policy, an unreadable file) return an Eva `ToolError` with the original message.
Schema-level problems (a missing `book`, a non-string `query`, a non-integer `limit`) are refused
by Eva's argument validation before the tool runs.

## Install

From the Eva Market catalog:

```bash
eva plugins install ereader-highlights --enable
```

Plugins are installed per profile: use `eva -p <profile> plugins install ereader-highlights --enable`
for another profile. The `ereader_highlights` toolset is on by default once the plugin is enabled;
turn it off with `eva tools disable ereader_highlights` (or from the Desktop toolset panel).

No dependencies and no environment variables: the plugin uses only the Python standard library,
and paths are handled with `pathlib`. Nothing needs a platform-specific wheel, so it runs on
NetBSD, FreeBSD, Linux, macOS and Windows alike.

Local development:

```bash
eva plugins manifest /path/to/ereader-highlights
eva plugins validate /path/to/ereader-highlights --require-sdk
eva plugins doctor /path/to/ereader-highlights
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /path/to/ereader-highlights/tests -q
```

## Configure

Copy the files off the device, or point the plugin at the mounted device itself. The settings live
under `plugins.entries.ereader-highlights.settings` (see `config_schema` in `plugin.yaml`) and are
also on the plugin's page in Eva's Settings UI:

```bash
eva config set --force plugins.entries.ereader-highlights.settings.sources \
  '["/Volumes/Kindle/documents/My Clippings.txt", "~/Books", "~/Backups/kobo/.adds/koreader/docsettings"]'
```

Or in `config.yaml`:

```yaml
plugins:
  entries:
    ereader-highlights:
      settings:
        sources:                     # files or folders
          - /Volumes/Kindle/documents/My Clippings.txt
          - ~/Books                  # KOReader keeps <book>.sdr folders beside the books
          - ~/Backups/kobo/.adds/koreader/docsettings
```

- A file named `metadata.<ext>.lua` (or its `.old` backup) is a KOReader sidecar. Any other file is
  read as Kindle clippings.
- In a folder and its subfolders, the plugin reads files named `My Clippings.txt` and KOReader
  sidecars. It skips hidden folders, does not follow links, and goes at most 12 levels deep.
- KOReader keeps sidecars beside the book by default. If it is set to keep them in its own
  `docsettings` or `hashdocsettings` folder, add that folder. On a Kobo it is hidden, under
  `.adds/koreader`.
- Book ids are stable: they come from the file's path, plus the title line (Kindle) or the
  document path (KOReader).

## How the Kindle file is read

`My Clippings.txt` gets every highlight, note and bookmark appended as you make it. Each clipping
has four parts, followed by a line of ten `=`:

1. the title line, "Title (Author; Other Author)";
2. a line describing the clipping;
3. a blank line;
4. the text.

- **Any language.** The describing line is in the Kindle's language and changed between firmware
  versions. The kind, page, location and date are found by their words in English, German, Spanish,
  Portuguese, Italian, Russian, Chinese and Japanese, all checked against real files. French and
  Dutch words are also known, but no real file in those languages was available to check them.

  Dates become `YYYY-MM-DD HH:MM:SS`. "PM" adds 12 hours and "12 AM" is midnight; in Chinese and
  Japanese the mark (下午, 午後…) comes before the time. The German "am" ("on") is not "AM". A date
  that cannot be read is left out, and the describing line is kept as it is.
- **Changed highlights.** When you extend, shorten or merge a highlight, the Kindle writes the
  result as a new clipping and keeps the old one. In one book, a highlight replaces an earlier one
  when two things hold:
  - their locations overlap (pages when there are no locations, as in PDFs);
  - one text contains the other (spacing ignored).

  `highlights_book` reports how many clippings were replaced.
- **Changed notes.** An edited note is written again at the same location; the latest counts.
- **Notes and highlights.** A note belongs to the highlight whose location range ends at the note's
  location, or else contains it; the nearest such highlight in the file wins. Without locations, a
  note belongs to the highlight on the same page right before or after it in the file. Other notes
  are listed on their own.
- **Clipping limit.** When a publisher's limit is reached, the Kindle writes a message instead of
  the text. It is returned as `notice`.
- **Some firmware** writes the page as a first location ("at location 174 | location 2665-2666"):
  the last location is the location and the first is the page.
- A byte-order mark anywhere, CRLF line ends, an en dash before the describing line (Russian), and
  a stray line above the title (left by some tools) are all accepted.
- **Deleted highlights stay listed.** Nothing in the file says that one was deleted on the device.

## How KOReader's sidecars are read

The rules follow KOReader's own code (`frontend/docsettings.lua`, `readerannotation.lua`,
`readerbookmark.lua`).

- **Which file.** A sidecar folder may hold `metadata.<ext>.lua` and its `.old` backup. KOReader
  reads the most recently modified one that loads and is not empty; a backup never wins over its
  own primary. The same book can have sidecars in several places (beside the book, in
  `docsettings`, in `hashdocsettings`). They are told apart by the `doc_path` they record, and the
  same rule picks one.
- **Since KOReader 2024.04** a book's notes are one `annotations` list in reading order. An entry
  with a start position is a highlight, and its `drawer` is the style. An entry without one is a
  page bookmark; its text ("in <chapter>") is made up by KOReader and is not reported. `pageref`
  (stable page numbers) is the page when present, otherwise `pageno`.
- **Older sidecars** keep `bookmarks` and `highlight`, which KOReader converts when the book is
  next opened. This plugin converts them the same way:
  - a bookmark's `notes` is the highlighted text;
  - its `text` is your note, unless it is the text KOReader wrote itself ("Page 12 … @ date", in
    any language);
  - the style comes from the `highlight` entry with the same positions and date;
  - for PDFs, stored highlights never match (as in KOReader), so the book's default style is used;
  - highlights from before 2014, which have no bookmark, are added unless `highlights_imported` is
    set.
- **Book details.** The title and authors come from the first of these that has them:
  1. your own edits in `custom_metadata.lua`;
  2. the book's `doc_props`;
  3. the older `stats`;
  4. the file name.

  `summary` holds the reading status (reading when missing), the rating (1–5) and the review.
- **Lua data.** The parser reads the data subset of Lua as LuaJIT does:
  - strings: every escape, long brackets and line continuations;
  - numbers: decimal and hexadecimal;
  - comments, and tables with positional, bracketed and named keys.

  A sidecar that does not load (a syntax error, a function call) is skipped with a warning, as
  KOReader itself would skip it.

## What it does on your machine (disclosure)

- **Reads only the sources you configure.** Folders are listed only to find the two kinds of file.
- **Read policy checks first.** Before opening a configured source path (a file or folder), the
  plugin calls Eva's `services.policy.check_read` with its absolute path. A refusal or a broken
  policy guard stops the call with a tool error; nothing is read.
- **Never writes.** The tests compare every file's bytes and modification time before and after
  running the tools.
- **No network.** The tests run all three tools with sockets refused.
- **Never runs anything.** KOReader's Lua files are parsed as data, never executed. The plugin runs
  no shell commands and starts no background work.
- **No credentials.**
- **Nothing kept between calls.** Each call reads the files again, so another profile never sees
  them.
- **Bounded work:**
  - clippings files over 64 MB and sidecars over 32 MB are not read;
  - tables nest at most 100 deep;
  - a Kindle describing line over 1,000 characters is skipped;
  - one source reads at most 200,000 files and folders;
  - telling changed highlights apart stops after 2 million comparisons per file, with a warning.

  Each highlight is compared only with those near it, so that limit is far from what real files
  need.
- Texts over 4,000 characters are cut in results, and the result says how long they were.

## Limits

- Only Kindle's `My Clippings.txt` and KOReader. Not read:
  - highlights kept only in Amazon's cloud (books from other sources, or from a Kindle app);
  - Kobo's own reader (`KoboReader.sqlite`);
  - Apple Books, PocketBook's own reader.
- A Kindle book is identified by its title line, so the same book from two clippings files is
  listed twice. So is a book that has both Kindle and KOReader notes.
- Nothing is cached, so every call reads the files again. Measured on an Apple M4 with Python 3.14:
  - a search over 74 real clippings files (4.4 MB, 11,466 clippings) and 76 KOReader sidecars
    takes 0.4 s;
  - a 22 MB clippings file (about 100,000 clippings) takes 1.8 s.

## Tests

Offline tests use the Eva SDK's `TestHost`/`FakeServices`/`FakePolicy` and write their own fixture
files in a temp directory: Kindle clippings in ten languages and several firmware layouts, and
KOReader sidecars in the 2024 and the older format, for EPUB and PDF. Their expected answers are
worked out by hand from the rules above. They cover:

- a grown highlight and an edited note;
- the clipping limit, a standalone note and a PDF note;
- a backup newer than its primary, and the same book in `docsettings`;
- `custom_metadata.lua`, auto-generated bookmark text and pre-2014 highlights;
- a broken sidecar, an empty one and a hidden folder;
- the read-policy check (a denied source refuses the call; a broken policy guard fails closed);
- no writes and no network, and bounded work on hostile files.

A Lua round-trip test runs when `lupa` is installed (Lua 5.1 itself writes 500 random tables the
way KOReader's `dump.lua` does; the parser must read back exactly what Lua reads back). Damaged-file
tests make 3,000 randomly damaged sidecars and 500 damaged clippings files and require a value, a
skipped file or a warning, never a crash.

Set `EREADER_HIGHLIGHTS_REAL` to files or folders (separated by the OS path separator) to also run
every tool on your own files.

```bash
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/ereader-highlights/tests -q
EREADER_HIGHLIGHTS_REAL="$HOME/Books" uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/ereader-highlights/tests -q -k real_sources
```

## Credits and license

MIT — see [LICENSE](LICENSE) for the full text. Copyright (c) 2026 nftpoetrist.

Adapted from [nftpoetrist/hermes-ereader-highlights](https://github.com/nftpoetrist/hermes-ereader-highlights)
(MIT) by Akita Labs for Eva.
