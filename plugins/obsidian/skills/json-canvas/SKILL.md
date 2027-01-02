---
name: json-canvas
description: Create and edit JSON Canvas files (.canvas) — text, file, link, and group nodes, connecting edges, colour presets, layout, and post-write validation. Use it for mind maps, boards, flowcharts, and any visual arrangement of notes.
---

# JSON Canvas files

A `.canvas` file is plain JSON with two collections, spec version 1.0
(https://jsoncanvas.org/spec/1.0/):

```json
{
  "nodes": [],
  "edges": []
}
```

Either collection may be omitted when empty. Everything else — placement,
styling, connections — hangs off the objects inside them.

## Generating a canvas

Build the document as data and serialise it; never assemble JSON by hand
with string concatenation. A serializer escapes quotes and newlines for
you, which removes the two most common ways a canvas file breaks. In
Python the whole job is:

```python
import json, secrets, pathlib

def nid():
    return secrets.token_hex(8)   # 16 lowercase hex characters

doc = {"nodes": [], "edges": []}
pathlib.Path("board.canvas").write_text(json.dumps(doc, indent=2, ensure_ascii=False))
```

`token_hex(8)` is the right id shape: 16 hex characters, collision chance
negligible, and it keeps every id the same length. Check your generated
ids against the ids already in a file before appending.

Write `.canvas` files directly to disk. Routing the JSON through a note
creation command that interprets `\n` escapes turns those escapes into
real newlines inside strings and corrupts the file.

## Nodes

Array order is stacking order: earlier nodes sit below later ones. Every
node carries `id`, `type`, integer `x`/`y`/`width`/`height` (the top-left
corner and box size, in pixels), and optionally `color`.

| `type` | Extra required field | What it shows |
|---|---|---|
| `text` | `text` | Markdown text |
| `file` | `file` | a vault file; optional `subpath` for a heading/block (`#Heading`) |
| `link` | `url` | an external URL preview |
| `group` | — | a labelled container; optional `label`, `background` (image path), `backgroundStyle` (`cover`, `ratio`, `repeat`) |

```json
{"id": "9d2c41aa07e35b18", "type": "text", "x": 0, "y": 0,
 "width": 380, "height": 170,
 "text": "# Kickoff\n\nAgree the **scope** before Friday."}

{"id": "51be88f0c2a947d3", "type": "file", "x": 460, "y": 0,
 "width": 380, "height": 260,
 "file": "Projects/Atlas/Brief.md", "subpath": "#Scope"}

{"id": "c4071d9e83b25a64", "type": "link", "x": 460, "y": 320,
 "width": 320, "height": 160,
 "url": "https://example.invalid/atlas-brief"}

{"id": "77aa10d53f6c902e", "type": "group", "x": -40, "y": -60,
 "width": 920, "height": 560, "label": "Atlas kickoff", "color": "4"}
```

Notes on the fields:

- Group children are just nodes whose boxes fall inside the group's box;
  there is no parent field. Keep children fully inside the bounds.
- `color` accepts a preset `"1"`…`"6"` or any hex string such as
  `"#3FA34D"`. Presets map to red, orange, yellow, green, cyan, purple in
  Obsidian's rendering, but the spec leaves the actual hues to the app.
- Text is Markdown. Line breaks inside the JSON string are `\n` escapes —
  a literal backslash-n in the rendered card means the string was
  double-escaped somewhere.

## Edges

Edges join node ids. `fromSide`/`toSide` choose the anchor (`top`,
`right`, `bottom`, `left`); `fromEnd` defaults to `none`, `toEnd` to
`arrow`, and each accepts `none` or `arrow`. `color` and `label` are
optional decoration.

```json
{"id": "2e8b5507d194ac63", "fromNode": "9d2c41aa07e35b18",
 "fromSide": "right", "toNode": "51be88f0c2a947d3", "toSide": "left",
 "label": "sourced from"}
```

## Common operations

- **New canvas** — start from the empty two-array document, add nodes with
  fresh ids, then edges, then validate (below).
- **Add a node** — parse the file, mint an id that collides with nothing
  present, place the box clear of its neighbours, append, and add any
  edges. Groups first: a group must appear earlier in the array than the
  nodes it should sit behind.
- **Connect two nodes** — an edge needs a fresh id plus both endpoint ids
  and, for tidy routing, explicit sides. A label is worth adding whenever
  the relationship is not "contains" or "leads to".
- **Edit or remove** — find the object by `id`, change the fields in
  place, and write the whole document back. Removing a node also means
  removing (or re-pointing) every edge that referenced it.

## Layout habits

- The surface is unbounded and coordinates may be negative; `x` grows
  rightward, `y` downward.
- Keep neighbouring boxes 50–100 px apart, and give group children
  20–50 px of clearance from the group border.
- Snap positions to multiples of 10 or 20; ragged coordinates read as
  carelessness at a glance.
- Widen boxes for CJK-heavy text by roughly half again the Latin sizing —
  those glyphs take more horizontal room per character.
- Rough sizes that work: small text 200–300 × 80–150, medium text
  300–450 × 150–300, large text 400–600 × 300–500, file previews
  300–500 × 200–400, link previews 250–400 × 100–200.

## Validate before you hand it over

Run through this list (a JSON parse plus these checks is a five-line
script):

1. The file parses as JSON.
2. No `id` appears twice across nodes and edges combined.
3. Every edge's `fromNode` and `toNode` exists in the node list.
4. Each node has its type's required field (`text`, `file`, `url`, or
   none for groups) and a `type` from the allowed four.
5. Side fields use only `top`/`right`/`bottom`/`left`; end fields only
   `none`/`arrow`.
6. Colours are presets `"1"`–`"6"` or valid hex.

Failures are almost always one of: a duplicated id, a dangling edge
endpoint, or a hand-edited string with an unescaped quote or newline.
Regenerate from data rather than patching characters.

Full worked boards are in [references/EXAMPLES.md](references/EXAMPLES.md).
Specification: https://jsoncanvas.org/spec/1.0/
