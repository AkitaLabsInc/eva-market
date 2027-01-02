---
name: obsidian-markdown
description: Author and revise Obsidian Flavored Markdown notes — internal wikilinks, embeds, callouts, YAML properties, tags, comments, highlights, mathematics, diagrams, and footnotes. Load it whenever editing a vault .md file.
---

# Writing notes in Obsidian Flavored Markdown

Ordinary Markdown carries most of a note. This skill covers only the extra
vocabulary Obsidian adds on top of it. Before writing, open a neighbouring
note or two and follow the vault's existing habits for property names, folder
layout, and link style; consistency beats inventing a parallel system.

## A note, from the outside in

1. Put YAML properties first when the note needs searchable metadata.
   [PROPERTIES.md](references/PROPERTIES.md) lists the recognized property
   kinds and the defaults Obsidian treats specially.
2. Write the body in plain Markdown, then connect related material with
   wikilinks (below) rather than filesystem paths or web URLs.
3. Pull in material from elsewhere with embeds where a live copy is better
   than a paraphrase. [EMBEDS.md](references/EMBEDS.md) covers notes,
   attachments, Bases, and search-result embeds.
4. Use callouts for asides the reader should notice at a glance;
   [CALLOUTS.md](references/CALLOUTS.md) has the built-in type names and
   how to define custom ones.
5. Re-read the finished note in reading view and follow every link you
   added; an unresolved link is a typo, not a feature.

## Connecting notes together

A double-bracket link names a note by its file name:

```markdown
[[Field Journal]]                       whole note
[[Field Journal|week twelve]]           same note, your own wording
[[Field Journal#Harvest]]               one heading inside it
[[Field Journal#^harvest-count]]        one identifiable block
[[#Next steps]]                         a heading in this note
```

Two details catch people out:

- **Aliases are display text, not addresses.** A note may declare alternate
  names in its `aliases` property and the link suggester will offer them,
  but resolution still targets the file name. `[[Week 12]]` will not find a
  file called *Field Journal.md* merely because *Week 12* is listed as an
  alias — write `[[Field Journal|Week 12]]` instead.
- **Pipes inside tables need escaping.** In a Markdown table the `|` of
  `[[Note|Label]]` reads as a cell boundary, so write `[[Note\|Label]]`.
  Also leave a blank line before a table that follows a paragraph, or the
  table may render as ordinary text.

### Addressing a single block

Append `^some-id` to a paragraph to give it a stable handle:

```markdown
The germination count doubled after the second watering. ^germination-count
```

Lists and blockquotes span several lines, so put the identifier on its own
line immediately after the block:

```markdown
> Rain held off until Thursday.

^rain-note
```

## Bringing other content in

Prefixing a link with `!` embeds instead of linking:

```markdown
![[Field Journal#Harvest]]              a section, live
![[greenhouse-schematic.png|640]]       an image, 640px wide
![[soil-survey.pdf#page=2]]             one page of a PDF
```

See [EMBEDS.md](references/EMBEDS.md) for sizing syntax, audio/video,
external images, embedding a `.base` view, and `query` blocks.

## Properties, tags, and comments

```yaml
---
title: Week twelve field journal
date: 2027-01-02
tags:
  - fieldwork
  - greenhouse
aliases:
  - Week 12
cssclasses:
  - journal
status: ongoing
---
```

`aliases` and `cssclasses` are honored by Obsidian itself; `tags` feeds
search and the graph. Full property kinds (text, number, checkbox, date,
date-time, list) and the tag character rules are in
[PROPERTIES.md](references/PROPERTIES.md). In short: a tag like
`#fieldwork/greenhouse` may contain letters, digits, `_`, `-`, and `/`, must
hold at least one non-digit, and ends at the first space.

Material that should stay in the file but out of sight goes between double
percents:

```markdown
Draft due Friday. %%confirm the count with the lab first%%
```

Longer asides can wrap whole paragraphs the same way.

## Callouts and highlights

```markdown
> [!warning] Water pressure dropping
> The north line lost pressure at noon; check the pump before reseeding.

> [!question]- Open question (folded)
> Did the second bed get the same feed mix?
```

The token after `!` selects the kind, bracketed text after it replaces the
heading, and a `-` (collapsed) or `+` (expanded) suffix makes the callout
foldable. [CALLOUTS.md](references/CALLOUTS.md) tabs the built-in kinds and
their colour/icon conventions, plus nesting and CSS-registered kinds.

Highlighting uses double equals: `==measure twice==`. Since Obsidian 1.14.1
a colour emoji directly inside the opening marker tints the highlight —
`==🟢sprouted==`, `==🟡watch==`, and so on for red, orange, yellow, green,
blue, purple. Any other emoji is just text.

## Mathematics and diagrams

Inline maths sits between single dollar signs, displayed maths between
double ones:

```markdown
Each bed holds $3 \times 1.2$ metres; the trial mean was $\bar{x} = 4.6$.

$$
\text{area} = \int_{a}^{b} f(x)\,dx
$$
```

Mermaid fences render diagrams, and a node can be made clickable back into
the vault:

````markdown
```mermaid
flowchart TD
    sow[Sow] --> germ{Germination}
    germ -->|yes| thin[Thin seedlings]
    germ -->|no| resow[Resow bed]
    thin -.-> journal
    class thin internal-link;
```
````

The `class … internal-link;` line is what turns a Mermaid node into a
wikilink-style jump (here it targets a note named after the node).

## Footnotes

Standard paired form, plus Obsidian's inline variant:

```markdown
The probe read high[^probe], probably a calibration drift.^[Or a loose
contact — worth rechecking in person.]

[^probe]: Average of three readings taken at noon.
```

## A complete short note

````markdown
---
title: Week twelve field journal
date: 2027-01-02
tags: [fieldwork, greenhouse]
status: ongoing
---

# Week twelve

Bench three doubled after the second watering. ^bench-one
See [[Field Journal#Harvest]] for the earlier counts.

> [!tip] Next visit
> Bring the spare pump seal.

- [x] Water both beds
- [ ] Re-measure bench three
  - [ ] Photograph the seedlings

![[greenhouse-bench-three.jpg|600]]

Compared against [[Soil Survey|the survey]] and the ==January 30== target.
````

## Documentation

- Flavoured Markdown overview: https://help.obsidian.md/obsidian-flavored-markdown
- Internal links: https://help.obsidian.md/links
- Embedding files: https://help.obsidian.md/embeds
- Callouts: https://help.obsidian.md/callouts
- Properties: https://help.obsidian.md/properties
