# Properties — the YAML block at the top of a note

Properties live between the opening and closing `---` fences, before any
body text. Obsidian parses that block as YAML, so ordinary YAML rules apply
(and YAML surprises apply too).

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
yield_kg: 4.5
seeded: true
harvested_at: 2027-01-09T08:15:00
related: "[[Soil Survey]]"
---
```

## Value kinds you can declare

| Kind | Writing it | Reading it back |
|---|---|---|
| Text | `status: ongoing` | plain string |
| Number | `yield_kg: 4.5` | numeric property, sortable and summable in Bases |
| Checkbox | `seeded: true` | boolean shown as a tick box |
| Date | `date: 2027-01-02` | calendar date, no time |
| Date & time | `harvested_at: 2027-01-09T08:15:00` | timestamp |
| List | `tags: [one, two]` or a YAML block list | multi-value property |
| Tags | only meaningful under the `tags` key | feed tag panes, search, and graph |

## Quotes matter for links

A property can hold a link to another note, but only as quoted text:

```yaml
related: "[[Soil Survey]]"     # a link
related: [[Soil Survey]]       # YAML reads this as nested lists — wrong
```

That second form is the classic accident: unquoted `[[...]]` is YAML's
flow-sequence syntax. Whenever a wikilink appears inside the property block,
wrap it in quotes. The same care applies to any text value containing
`: `, leading `[`, or other YAML punctuation.

## The three names Obsidian itself understands

- **`tags`** — the note's tags. They appear in the tag pane and graph view
  and are matched by `tag:` search terms.
- **`aliases`** — alternate titles. Obsidian offers them when you type a
  link, but a finished `[[Alias]]` does **not** resolve through them;
  resolution uses the file name. To display an alias while linking
  correctly, use the file name with display text: `[[Field Journal|Week 12]]`.
- **`cssclasses`** — class names added to the note's container in reading
  and editing views, for vault-wide CSS snippets to target.

Every other key is your own metadata, surfaced in the properties panel and
available to Bases, templates, and queries.

## Tag spelling

Inline tags (`#greenhouse/north-bench`) and frontmatter tags share one
grammar:

- allowed characters: letters in any script, digits, `_`, `-`, and `/` for
  hierarchy;
- at least one character must be non-numeric — `#2027` alone is not a tag,
  but `#2027-harvest` is;
- whitespace terminates a tag, so `#north bench` tags the note only with
  `#north`.

```yaml
---
tags:
  - fieldwork
  - greenhouse/north-bench
---
```
