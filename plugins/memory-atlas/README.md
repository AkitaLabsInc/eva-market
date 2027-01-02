# Memory Atlas

A **holographic mind-map** over Eva's library and Eva Echo archive — the spatial, linked layer
that turns a shoebox of notes into an explorable memory palace.

## How it works

1. **Extract** — files become editable, copyable text:
   - markdown/text/CSV/JSON direct; HTML stripped to prose
   - `.docx`, `.odt`, `.xlsx`, `.pptx`, `.epub` unpacked from their zip XML
   - `.pdf` via `pypdf`/`PyPDF2`/`pdfminer` when present, else a built-in extractor that handles Flate streams, literal/hex strings, TJ arrays, Td/TD/T* line breaks and ToUnicode CMaps (bfchar/bfrange)
   - images via OCR: `tesseract` when installed, else `gocr`/`ocrad` over a netpbm conversion (small pkgsrc installs: gocr adds ~10 MB, ocrad <1 MB) — otherwise recorded honestly as `needs_ocr`
2. **Chunk** — long texts split into ~1200-char overlapping chunks linked `part_of` their file, with character spans (and PDF page numbers where present).
3. **Link** — entity nodes from capitalized phrases, `[[wikilinks]]`, frontmatter tags and
   Eva Echo keywords (all aliased for recall); exact-content dedupe by sha; near-duplicate
   flagging by token Jaccard ≥ 0.85; rare-token co-occurrence edges weighted by rarity.
4. **Layout** — union-find clusters over strong edges, placed deterministically on a
   golden-angle sphere. Every node has stable `x/y/z` + cluster coordinates.
5. **Recall** — four channels fused with reciprocal-rank fusion:
   FTS5 keyword · entity/alias expansion · graph-walk neighbours of the best seeds ·
   recency. Results say which channels found them.
6. **Cache** — query results and per-node context packs (self + neighbour titles) precached
   in sqlite; any ingest/layout invalidates and rebuilds.

Storage: one stdlib sqlite file at `<profile>/memories/atlas.db`. No network, no telemetry,
source files never modified.

## Upgrade features

- **Incremental ingest** — unchanged files (mtime + size + sha) are skipped; files that vanish are purged with their chunks.
- **Provenance** — every chunk stores its character span in the source file; search results carry `span` + `source_path`. PDF text is annotated with `--- page N ---` markers so chunks also carry `page_start`/`page_end`.
- **Entity hygiene** — stopword/head-stripping at extraction, `cleanup_entities` (drops zero-edge leftovers), and `eva atlas merge` (folds case/punctuation/plural variants into the most-connected spelling).
- **Vector channel** — local TF-IDF hashed embeddings (corpus IDF, no model, no network) join the fusion; weighted RRF (FTS dominant, chunks fold into parents by their best score, title-overlap boost).
- **Graph algorithms** — PageRank centrality stored per node; `eva atlas path A B` for shortest connections.
- **Temporal facts** — Eva Echo's versioned slot facts are imported as notes with `supersedes` edges; versions whose content differs materially also get a `conflict` edge (`eva atlas conflicts`).
- **Obsidian export** — `eva atlas export` writes the atlas as a markdown vault with wikilinks + index.
- **Interactive map** — `eva atlas viz` writes a self-contained HTML page (canvas, drag to rotate, wheel zoom, search box) with no external dependencies.

## Setup

```bash
eva atlas ingest                                   # default roots: memories/, library/, /root/Documents
eva atlas ingest --root /path/to/notes --root ~/papers
eva atlas search "precache graph neighbours"
eva atlas node "Atlas Plan"
eva atlas map
eva atlas stats
eva atlas path "Atlas Plan" "Eva Echo"    # how are they connected?
eva atlas export --out ~/atlas-vault       # markdown vault with wikilinks
eva atlas viz                              # interactive HTML map → <profile>/atlas-map.html
eva atlas merge                            # fold entity name variants
eva atlas conflicts                        # fact slots whose versions changed materially
```

Settings (`plugins.entries.memory-atlas.settings`): `roots`, `chunk_chars`, `max_file_mb`,
`include_archive` (import Eva Echo notes on ingest — on by default).

## Tools (toolset `memory_atlas`)

| Tool | Purpose |
|---|---|
| `atlas_search` | Multichannel recall with channel attribution |
| `atlas_node` | One node by id/title/alias/prefix + position + neighbours |
| `atlas_ingest` | Full extract→link→layout→precache sweep |
| `atlas_stats` | Nodes by kind, edges, clusters, cache size |
| `atlas_map` | Holographic points (x/y/z, cluster) for visualization |
| `atlas_precache` | Rebuild per-node context packs |
| `atlas_path` | Shortest path between two nodes with edge kinds |
| `atlas_export` | Markdown vault export (Obsidian-style wikilinks) |

Eva Echo `archive_*` tools remain the store for notes/facts — Atlas maps the library and
files *around* them and recalls across both.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

Twelve offline tests (tmp library + fake archive.db): extraction across md/html/docx/pdf/png,
tree ingest with dedupe + entity aliases + layout coordinates, multichannel search firing
the FTS channel, precache + query cache, archive.db import, incremental ingest + purge,
span provenance, entity hygiene, pagerank/path, vector channel, Obsidian export, fact
history, map HTML export, and the CLI + tools.
