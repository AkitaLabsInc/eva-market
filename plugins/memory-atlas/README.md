# Memory Atlas

**Which meeting changed the launch date, and where did we record the decision?** Memory Atlas connects files, people, projects and saved [Eva Echo](https://github.com/AkitaLabsInc/eva/blob/main/plugins/memory/memory-archive/README.md) facts in a searchable local map. Follow a link back to the source, compare versions or open an interactive 3D view in your browser.

## Try it with two notes

Install from Eva Market. Atlas works with or without Echo.

```sh
eva plugins install memory-atlas --enable
library=$(mktemp -d)
printf '%s\n' '[[Project Aurora]] moved its launch to June 4.' > "$library/Minutes.md"
printf '%s\n' 'The [[Project Aurora]] team approved the release checklist.' > "$library/Checklist.md"
eva atlas ingest --root "$library" --no-archive
eva atlas search "launch" --limit 3
eva atlas node "Project Aurora"
eva atlas path "Minutes" "Checklist"
eva atlas viz
```

Open the reported HTML file to rotate the map, zoom and search. The sample adds two files to the active profile’s index. To remove them, delete the two sample files and scan the empty directory again before removing it.

**Upgrading from 0.1.0** — run `eva plugins update memory-atlas`, then `eva atlas ingest` with your usual roots. The first scan refreshes older file records, aliases, chunks and imported Echo versions. Start a new Eva session to load updated tools.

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
| `node "ref"` | `atlas_node` | Excerpt, neighbours, version information and coordinates |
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

The default outputs are `atlas-map.html` and `atlas-vault/` in the profile. Use `--out` to choose a separate destination outside your library. The Markdown exporter distinguishes repeated titles, preserves unrelated files and refreshes its own generated files. It leaves older exports on disk. Review output for private information and older decisions before sharing.

## Test from an Eva checkout

```sh
scripts/run_tests.sh /path/to/eva-market/plugins/memory-atlas/tests/test_memory_atlas.py
eva plugins validate /path/to/eva-market/plugins/memory-atlas --require-sdk
```

The offline tests use temporary libraries and archives. The image fallback integration test needs Netpbm and either GOCR or GNU Ocrad.
