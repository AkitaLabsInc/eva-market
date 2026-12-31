# Zotero for Eva

First-party [Eva](https://github.com/AkitaLabsInc/eva) plugin that lets the agent search and read
the papers in your Zotero library before it goes to the web. It builds a local, read-only
full-text index from a copy of Zotero's database, so it works with Zotero open or closed, needs
no API key and installs no Python packages.

Adapted from [gerdosi/hermes-zotero](https://github.com/gerdosi/hermes-zotero) (MIT, © Gábor
Erdősi).

Ask Eva things like:

- "What does my library say about SCD1 and ferroptosis? Cite the papers."
- "Is the retatrutide phase 3 trial in my Zotero library? If not, find it online."
- "What did I highlight in the NEJM paper 'Managing Obesity'?"

The agent searches your library first, sees whether it covers the topic well (`strong`), partly
(`thin`) or not at all (`none`), reads the relevant passages, and cites them. It uses the web only
for what your library lacks.

## What you get

- **Four tools:** `zotero_search`, `zotero_read`, `zotero_status` and `zotero_sync` (details below).
- **A skill**, `zotero:zotero-library`, that tells the agent to use your library before the web and how to read the results.
- **A command**, `eva zotero`, with `doctor`, `snapshot` and `sync`.
- **Tables and provenance flags**, if you supply your own Markdown conversions: tables are searched and read as tables, and papers read by OCR are flagged. See [the corpus guide](docs/CORPUS.md).

## Requirements

- Eva 1.1.0 or later.
- Zotero desktop, with its data directory on the same computer. Tested with Zotero on macOS; the Linux, NetBSD/FreeBSD and Windows paths are implemented and use the Python standard library only.
- Zotero's full-text indexing on (the default), so that Zotero has extracted the text of your PDFs.

## Install

From the Eva Market catalog:

```bash
eva plugins install zotero --enable
eva zotero doctor      # finds your Zotero data directory and shows the settings
eva zotero sync        # builds the index; safe to stop and run again, it resumes
```

Plugins are installed per profile: use `eva -p <profile> plugins install zotero --enable` for
another profile. If you use the Eva gateway (the desktop app or a messaging channel), restart it
afterwards so it loads the plugin.

**Updating from an older index:** the index has a schema version, and a plugin update with a new
layout rebuilds it once. After the update run `eva zotero sync` (it takes about as long as the
first sync), or let the agent call `zotero_sync` until it reports `done: true`. Until then the
tools answer with the error `index_outdated`.

`doctor` looks for Zotero's data directory in Zotero's own `prefs.js`, then in `~/Zotero`. If it is
somewhere else, set `zotero_data_dir` (see Settings).

## Tools

| Tool | What it does |
| --- | --- |
| `zotero_search` | Full-text search over your library, ranked by passage (BM25). Returns short snippets and a `coverage` verdict: `strong`, `thin` or `none`. Filters: `collection`, `tag`, `year_from`, `year_to`, `library`. `in_tables` = true searches only inside tables. `doi` checks whether you hold a given paper. |
| `zotero_read` | Reads a bounded part of one paper: at the best match for a query, or at an offset to page on. `mode` = `annotations` returns your own highlights, comments and notes instead. `mode` = `tables` lists the paper's tables, and with `table` = N returns one as rows. Every result carries a citation line. |
| `zotero_status` | Whether the index is ready, what it holds, when the snapshot was taken, and what to do next. |
| `zotero_sync` | Adds new and changed papers to the index. Each call stops after `budget_seconds` (default 30) and the next call resumes. |

The coverage verdict counts papers that hold every search word in one passage. `strong` means at
least 8 such papers, at least 2 of them from the last 5 years; `thin` means fewer; `none` means no
paper has them all. The three numbers are settings.

## Keeping the index up to date

New papers reach the index in one of three ways:

- Run `eva zotero sync` yourself. Re-checking an unchanged library takes a second or two.
- Ask the agent ("bring my Zotero index up to date"); it calls `zotero_sync`.
- Schedule it without the agent, so no model is called. Save this as `zotero-sync.py` in Eva's
  `scripts` folder (`~/.eva/scripts/`):

  ```python
  import subprocess

  proc = subprocess.run(["eva", "zotero", "sync"], capture_output=True, text=True, timeout=3600)
  if proc.returncode != 0:
      print(f"eva zotero sync failed ({proc.returncode}):\n" + (proc.stdout + proc.stderr)[-2000:])
  ```

  Then run `eva cron create "17 4 * * *" --no-agent --script zotero-sync.py --name "Zotero index sync"`.
  Eva runs it every night at 04:17 while its gateway is running. It prints nothing when the sync
  works, so you only hear about failures.

## Settings

Set them with `eva config set --force plugins.entries.zotero.settings.<name> <value>`, for example:

```bash
eva config set --force plugins.entries.zotero.settings.libraries '["user", "1234567"]'
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `zotero_data_dir` | empty | Zotero data directory. Empty: found from Zotero's `prefs.js`, then `~/Zotero`. |
| `markdown_path` | empty | Optional folder of your own Markdown conversions (see Text sources). |
| `libraries` | `["user"]` | Libraries to index: `user` (My Library) and group IDs (the number in the group's address on zotero.org). |
| `coverage_strong_min` | 8 | Papers needed for a `strong` verdict. |
| `coverage_recent_min` | 2 | Recent papers needed for `strong`. |
| `coverage_recent_years` | 5 | How many years count as recent. |
| `sync_batch_items` | 200 | Papers indexed per database transaction during a sync. |
| `sync_tool_budget_seconds` | 30 | Time limit of one `zotero_sync` call (5–60). |
| `read_max_chars_default` | 4000 | Characters `zotero_read` returns when the agent does not ask for a size. |
| `read_max_chars_cap` | 12000 | Most characters one `zotero_read` call returns. |

## Text sources

For each paper the index takes the best text it can find, in this order:

1. **Your own Markdown**, if `markdown_path` is set: one file per paper, named `K:<Zotero item key>.md` or `doi_<DOI>.md` (the DOI in lower case, with every character other than letters, digits, dots and hyphens replaced by `_`), directly in that folder or in its `library` subfolder. Files under 200 bytes are skipped. Headings become sections in the results. A file can also carry a small header (`ocr: true`) and a section of structured tables; [the corpus guide](docs/CORPUS.md) has the format and advice on producing such files. The plugin itself contains no converter.
2. **Zotero's full-text cache** (`.zotero-ft-cache` next to each stored PDF), the text Zotero extracted itself.
3. **The title and abstract** only.

Results say which source was used and flag papers whose body text is missing: `body_not_read` (no text found), `scanned_or_empty` (a stored PDF with little or no extracted text: a scan without OCR, or a PDF Zotero has not indexed yet) and `truncated` (Zotero indexed only the first pages; raise Zotero's indexing limits to fix it). Two more flags describe the text itself: `ocr` (your Markdown file says the text came from OCR, so digits and symbols may be wrong) and `text_damaged` (the text shows clear conversion damage, such as words run together or missing letters; search can miss such a paper).

## Citations

Every `zotero_read` result has a citation line. When Zotero is running and its local API is on, the citation is Zotero's own APA reference. Otherwise it is an approximate author-year line built from the index and marked `approximate: true`.

Zotero's local API is off by default. To switch it on: Zotero → Settings → Advanced → "Allow other applications on this computer to communicate with Zotero". The plugin asks Zotero at `http://127.0.0.1:23119/api` (Zotero 7's local API, loopback only) and bypasses proxy settings for that request. While it is on, any program on your computer can read your library through it. The plugin works either way.

## Disclosures

What the plugin reads, writes and connects to:

- **Reads outside its own folder:** your Zotero data directory (it copies `zotero.sqlite` and its write-ahead log, and reads the `.zotero-ft-cache` text files in `storage/`), Zotero's profile file `prefs.js` (only to find the data directory), and the `markdown_path` folder if you set one.
- **Writes:** only to its own plugin data directory (`plugin-data/zotero` in the active Eva profile): the snapshot copy, the FTS5 index and a lock file. Zotero's own database is only copied, never written to, locked or opened with SQLite.
- **Network:** one kind of request, to Zotero on the same computer (`http://127.0.0.1:23119`), to fetch a formatted citation. It succeeds only when Zotero's local API is switched on. Nothing else goes over the network, and the request bypasses any proxy settings.
- **No telemetry, no credentials, no shell commands, no background processes.** The plugin runs only when the agent calls a tool or you run `eva zotero`.
- **Privacy:** the index holds the full text of your papers. It stays in the plugin's data folder; to remove it, delete that folder after uninstalling.

## Disk space and speed

The index needs about 180 KB per paper with full text, plus a copy of `zotero.sqlite`. Measured on an Apple-silicon MacBook Air with 19,290 papers: a first sync of about 2.5 minutes (which also converts tables and checks each paper's text for damage), a 3.5 GB index plus a 163 MB snapshot, a re-check of an unchanged library in under 2 seconds, and searches in under half a second.

## Limitations

- Search is lexical (BM25 with stemming), not semantic: it finds the words you search for, not their synonyms. The skill tells the agent to use scientific names rather than brand names.
- Papers whose PDFs have no text layer are searchable by title and abstract only, unless you supply Markdown for them.
- Annotations are read from the snapshot when asked for; they are not searchable.
- Tables are recognised only in the structured-tables section of your own Markdown files. Tables in Zotero's extracted text, and pipe tables in the body of a Markdown file, are plain text.
- The `text_damaged` flag is one-sided: a paper without it can still have flaws in its text.
- The plugin never changes your Zotero library: no tagging, filing or editing.

## Development

The plugin is pure Python standard library (SQLite FTS5) plus the Eva SDK glue; it has no third-party dependencies and no platform gates. Offline tests use the SDK `TestHost` and build small Zotero libraries of their own; they never touch yours. Run them from an Eva checkout so `hermes_sdk` imports:

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/zotero/tests -q
```

Validation:

```bash
eva plugins manifest /srv/eva-market/plugins/zotero --check
eva plugins validate /srv/eva-market/plugins/zotero --require-sdk
eva plugins doctor /srv/eva-market/plugins/zotero
```

On NetBSD, where `uv run --with pydantic` cannot build `pydantic-core`, keep the Eva install
venv's site-packages on `PYTHONPATH` and ask uv only for pytest:

```bash
SP=$(ls -d /srv/eva-home/installs/*/environments/*/venv/lib/python3.14/site-packages | head -1)
cd /srv/eva-agent && PYTHONPATH=/srv/eva-agent:$SP uv run --python /usr/pkg/bin/python3.14 --with pytest pytest -q /srv/eva-market/plugins/zotero/tests
```

## License

MIT. See [LICENSE](LICENSE). This Eva plugin wrapper is adapted from gerdosi/hermes-zotero (MIT, © Gábor Erdősi) and maintained by Akita Labs under MIT.
