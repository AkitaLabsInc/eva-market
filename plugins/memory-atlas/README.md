# Memory Atlas

**Which meeting changed the launch date, and where did we record the decision?** Memory Atlas connects files, people, projects and saved [Eva Echo](https://github.com/AkitaLabsInc/eva/blob/main/plugins/memory/memory-archive/README.md) facts in a searchable local map. Follow a link back to the source, compare versions or open an interactive 3D view in your browser.

**Project direction** · Shaun Ollivierre, CEO of Akita Labs Inc. Atlas builds on a simple principle for agent memory. You should be able to follow an answer back to the document and the decision that support it.

## Try it with two notes

Install from Eva Market. Atlas works with or without Echo.

```sh
eva plugins install memory-atlas --enable
library=$(mktemp -d)
printf '%s\n' '---' 'aliases: [Aurora, "Release plan"]' 'tags: [rollout]' '---' \
  '# Timing' 'Launch on June 4.' > "$library/Project Aurora.md"
printf '%s\n' 'Approved [[Project Aurora#Timing|the new date]].' > "$library/Minutes.md"
eva atlas ingest --root "$library" --no-archive
eva atlas search "launch" --limit 3
eva atlas node "Release plan" --json
eva atlas path "Minutes" "Aurora" --json
eva atlas viz
```

Look for `Minutes` in the plan’s `backlinks`. The reference records line 1, the heading `Timing` and the label `the new date`. The path shows a direct `links_to` edge. Open the reported HTML file to rotate the map, zoom and search. The sample adds two files to the active profile’s index. To remove them, delete the two sample files and scan the empty directory again before removing it.

**Upgrading from 0.1.x** — run `eva plugins update memory-atlas`, then `eva atlas ingest` with your usual roots. The first scan refreshes older file records, aliases, chunks and imported Echo versions. Start a new Eva session to load updated tools.

**Upgrading to 0.2.1** — run `eva plugins update memory-atlas`. If you indexed the profile’s `memories/` folder, repeat `eva atlas ingest` with that folder included. Atlas removes the generated `memories/atlas-eval.md` from the index and leaves the report on disk. A note with the same filename elsewhere stays searchable. Question words such as “what” can no longer promote an unrelated recent file.

With Eva Echo active, open **Memory** in the Eva Webapp or Desktop sidebar to browse linked files and current memories together. Select **Timeline** to read a list or choose a date to see earlier versions of Echo facts. The dated view excludes unversioned files.

## Choose what to index

Set defaults under `plugins.entries.memory-atlas.settings` in the profile’s `config.yaml`. Merge these keys into your existing configuration.

```yaml
plugins:
  entries:
    memory-atlas:
      settings:
        roots: ["~/Documents/Project Aurora", "~/papers"]
        chunk_chars: 1200
        max_file_mb: 20
        include_archive: true
```

- `--root` accepts a file or directory. Repeat it for multiple paths. Command-line roots supplement configured roots. If neither is supplied, Atlas scans existing `memories/` and `library/` directories in the profile and `/root/Documents` when present.
- Each run considers up to 2,000 files. Text, Markdown, CSV, JSON, HTML, DOCX, ODT, XLSX, PPTX, EPUB and text PDFs have local extractors. PDF page ranges depend on the extractor and available text. Image-only PDFs may need external preprocessing.
- For image files, Atlas tries Tesseract, then GOCR or GNU Ocrad with Netpbm. Images without usable text appear under `needs_ocr` and are retried on subsequent scans. Use `eva atlas ingest --json` to see skipped files, errors and counts.
- Atlas checks each source’s SHA-256 and chunk size. Unchanged documents reuse their graph and vectors when the corpus is unchanged. Paths stay distinct, including identical copies. Shortening a file replaces its old chunks. Atlas removes confirmed deletions under scanned roots, including empty directories. It preserves other roots and inaccessible sources.
- `--no-archive` skips an Echo refresh for that run. `include_archive: false` changes the default. Both leave previously indexed records in place. Atlas skips Echo’s generated reports, inbox and distillation state in the profile’s memory directory.

## Use an existing Obsidian vault

Point `eva atlas ingest --root "$HOME/Project Notes"` at a folder of Markdown notes. Atlas reads the files directly. Your notes remain the source of truth. You can use Atlas with Obsidian closed, or with a plain Markdown folder.

- **Follow a decision.** Atlas understands common [internal links](https://obsidian.md/help/links) such as `[[Plan/New date#Timing|decision]]` and `[decision](Plan/New%20date.md#Timing)`. It skips fenced code and inline code. Each `outgoing` link and [backlink](https://obsidian.md/help/plugins/backlinks) records its source line. These explicit references are separate from inferred neighbours.
- **Find a renamed project.** Put [aliases](https://obsidian.md/help/aliases) and tags in the opening Markdown properties, as inline lists or one item per line. Try `eva atlas node "Aurora"` or `eva atlas search "Release plan"`. A display label applies to that link alone. The reader supports common lists of strings and skips complex YAML structures.
- **Resolve a broken link.** Run `eva atlas stats` for counts of aliases, resolved links and unresolved links. Each occurrence counts once. Check `eva atlas node "Minutes" --json` for `unresolved` entries marked `missing` or `ambiguous`. If two notes share a title, specify a path like `[[North/Plan]]`. Use a full file path or a node ID to inspect a note across several vaults.
- **Refresh after edits.** Repeat ingest with the same roots. The index reconnects links when files move, appear or disappear, even when the referring note is unchanged. Atlas never rewrites links in the originals.

Each root defines a scope for explicit Markdown links. Nested folders with their own `.obsidian` directory form separate scopes. Directory scans skip `.obsidian`, `.git` and `.trash`. Search and inferred relationships still cover all sources indexed by the profile. Use separate Eva profiles when libraries must stay isolated.

## OCR on NetBSD and EvaOS

For printed text in images, Tesseract runs first. If it is unavailable, fails or returns no text, Atlas converts the image with Netpbm and tries GOCR followed by GNU Ocrad. Install the engines you want on the machine running Eva. They must be on that process’s `PATH`.

Check available space and preview the packages as an administrator.

```sh
df -h / /var
pkgin -n install tesseract
pkgin -n install gocr ocrad netpbm
```

On our NetBSD 11.1 test system, pkgin reported an 865 MB download and 1,104 MB of installed files for Tesseract and Leptonica. Allow room for the package cache as well. The smaller fallback set needed about 11 MB installed. Package sizes vary by host. Run `pkgin install tesseract` for the primary engine or `pkgin install gocr ocrad netpbm` for the smaller set. Both can coexist.

With Netpbm installed, test a real image in a temporary folder.

```sh
sample=$(mktemp -d)
pbmtext -builtin fixed -space 4 'ATLAS OCR 2027' | pnmtopng > "$sample/sample.png"
eva atlas ingest --root "$sample" --no-archive --json
eva atlas search "2027" --json
```

Check the result’s `source_path` and excerpt. To remove the sample from the index, delete `sample.png` and rescan the empty folder. For a failed read, check `needs_ocr` and run `tesseract --list-langs` if installed. Rescan after installing an engine. OCR retries images that still need text. A scanned PDF needs its pages converted to images first.

## Find evidence and compare decisions

Search combines SQLite FTS5 keywords, local TF-IDF similarity on matching documents, entity aliases, graph neighbours and recency. Tags, `[[wikilinks]]`, capitalised names, Echo keywords and uncommon shared terms connect sources. Near-duplicate links compare a sample of up to 400 other files and notes. Links are clues to review against the original text.

```sh
eva atlas ingest --root "$HOME/Project Notes" --root "$HOME/papers" --json
eva atlas search "rollout" --limit 5 --json
eva atlas conflicts
eva atlas stats
eva atlas map --json
eva atlas precache
eva atlas merge
eva atlas export --out "$HOME/atlas-vault"
```

- Search results include the source path, matching channels and excerpt. Chunk spans are character offsets in extracted text, with an exclusive end. Page numbers are available when the extractor identifies pages. Use a node ID to disambiguate identical titles.
- Atlas reads Echo’s `memories/archive.db` as a snapshot. Run ingest after changing a fact. Search excludes closed and superseded versions. Node inspection, paths, the map and exports can include history. `conflicts` flags changes such as differing dates or negations for review. Ask Echo for `archive_get(slot="atlas.launch", as_of="2026-03-03")` to check the plan in force on a date.
- With Echo active and Atlas installed and enabled in the same profile, automatic recall gives current Echo matches priority. Matching library excerpts can fill the remaining space within three excerpts and 900 characters total. Set `plugins.entries.memory-archive.settings.atlas_recall` to `false` to keep Atlas available only on request. Start a new session after changing settings.

## Commands and tools

All commands below accept `--json`. The eight tools use the `memory_atlas` toolset.

| `eva atlas` command | Tool | Result |
| --- | --- | --- |
| `ingest` | `atlas_ingest` | Refresh the index and rebuild affected caches |
| `search "query"` | `atlas_search` | Ranked results, up to 50 |
| `node "ref"` | `atlas_node` | Aliases, outgoing links, backlinks, unresolved targets, neighbours and source excerpt |
| `path "A" "B"` | `atlas_path` | Shortest connection within the requested depth |
| `stats` | `atlas_stats` | Index location, counts and clusters |
| `map` | `atlas_map` | Cluster membership and 3D coordinates |
| `precache` | `atlas_precache` | Rebuild up to 5,000 neighbourhood summaries |
| `export` | `atlas_export` | Write up to 5,000 Markdown notes with an index and wikilinks |
| `viz` | CLI | Write a self-contained HTML map |
| `merge` | CLI | Combine spelling, case and plural variants of entities |
| `conflicts` | CLI | Review material changes between successive fact versions |

## Local data and exports

Atlas stores extracted text, paths, graph data and cached search results under `memories/atlas.db` in the active profile. Its indexing and ranking run locally without a network service. Excerpts returned to Eva can reach the selected chat model.

The default outputs are `atlas-map.html` and `atlas-vault/` in the profile. Use `--out` to choose a separate destination outside your library. The Markdown exporter keeps aliases in frontmatter and writes resolved targets under `Outgoing` using their exported filenames. Obsidian can generate backlinks from those references. `Linked` lists additional inferred connections. The exporter distinguishes repeated titles, preserves unrelated files and refreshes its own generated files. It leaves older exports on disk. Review output for private information and older decisions before sharing.

## Test from an Eva checkout

```sh
scripts/run_tests.sh /path/to/eva-market/plugins/memory-atlas/tests/test_memory_atlas.py
eva plugins validate /path/to/eva-market/plugins/memory-atlas --require-sdk
```

The offline tests use temporary libraries and archives. The image fallback integration test needs Netpbm and either GOCR or GNU Ocrad.
