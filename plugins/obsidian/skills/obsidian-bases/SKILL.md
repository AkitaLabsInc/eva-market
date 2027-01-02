---
name: obsidian-bases
description: Build and maintain Obsidian Bases (.base files) — global and per-view filters, computed formula properties, custom summaries, sorting, grouping, and the table, cards, list, kanban, and map views. Use it for database-style views over vault notes.
---

# Obsidian Bases

A `.base` file is YAML that describes a live query over notes: which files
qualify, what computed columns to derive, and how to present the result.
Nothing is copied into the file; open it and Obsidian runs the query.

## Putting a base together

1. **Choose the population first.** Write the top-level `filters` so the
   file set is right before you think about columns — by folder, tag,
   extension, or property values.
2. **Add computed columns** under `formulas` when a property is derived
   (days left, a label, a formatted amount) rather than stored.
3. **Name things for humans** in the top-level `properties` block
   (`displayName`). Note properties there need the `note.` prefix; see the
   naming rules below.
4. **Lay out one or more views.** Each view picks a `type`, states which
   properties to show in `order`, and may narrow, sort, group, or cap its
   own results.
5. **Check the YAML mechanically**: parse it, confirm every
   `formula.<name>` you reference is defined, and quote strings that
   contain YAML punctuation. Then open the file in Obsidian — if Bases is
   not enabled under Settings → Core plugins, the file will not render as
   a base at all, which looks identical to a broken one.
6. **Iterate in the app.** A view that renders but sorts wrong is usually a
   `sort` direction or grouping mistake (below), not a syntax error.

## The file, section by section

```yaml
# Runs against every view in this base.
filters:
  and:
    - 'status == "active"'
    - not:
        - 'file.hasTag("archived")'

# Computed properties, usable in every view as formula.<name>.
formulas:
  total_cost: "price * quantity"

# Human-readable column headings. Note properties need the note. prefix
# here or the displayName is silently dropped.
properties:
  note.owner:
    displayName: "Owner"
  formula.total_cost:
    displayName: "Total"
  file.ext:
    displayName: "Type"

# Extra aggregates beyond the built-in summaries.
summaries:
  spread: "values.max() - values.min()"

views:
  - type: table
    name: "Active work"
    limit: 25
    filters: 'priority > 2'          # narrows this view only
    groupBy:
      property: status
      direction: ASC
    groupOrder: [queued, active, null]
    sort:
      - property: due
        direction: DESC
    order:
      - file.name
      - status
      - formula.total_cost
    summaries:
      formula.total_cost: Sum
```

Sections you may omit entirely: `formulas`, `properties`, `summaries`, and
the per-view `limit`, `groupBy`, `groupOrder`, `sort`, `filters`,
`summaries`.

## Selecting files: filters

A filter slot holds either one expression string or a single-key mapping
whose key is exactly one of `and`, `or`, `not`, with a list of sub-filters
as the value. Nesting those keys builds arbitrary combinations:

```yaml
filters:
  or:
    - file.hasTag("seedling")
    - and:
        - file.hasTag("bed")
        - file.hasLink("Field Journal")
    - not:
        - file.hasTag("dormant")
        - file.inFolder("Cold Store")
```

Inside an expression, comparisons and logic use `==`, `!=`, `>`, `<`,
`>=`, `<=`, `&&`, `||`, and `!`. The same expression grammar drives
formulas, so a filter like `'due < today()'` or
`'file.ext == "md"'` can be reused verbatim in a formula.

## Names for values: properties

Three namespaces feed every clause (filters, formulas, `order`, `sort`,
`groupBy`):

- **Note properties** come from a file's frontmatter. Write them bare
  (`status`) or qualified (`note.status`) — both work in expressions.
- **File properties** describe the file itself; `file.` is mandatory.
- **Formula properties** are your computed columns, always
  `formula.<name>`.

The one place the qualifier is *not* optional is the top-level
`properties:` block: `status:` there is ignored and the column keeps its
raw name, while `note.status:` with a `displayName` renames the heading.
An empty `displayName: ""` behaves the same as a missing one — give the
column a real label or leave the entry out.

| File property | Kind | Meaning |
|---|---|---|
| `file.name` | text | file name with extension |
| `file.basename` | text | file name without extension |
| `file.path` | text | vault-relative full path |
| `file.folder` | text | containing folder |
| `file.ext` | text | extension, e.g. `md` |
| `file.size` | number | size in bytes |
| `file.ctime` / `file.mtime` | date | creation / modification time |
| `file.tags` | list | every tag on the file |
| `file.links` | list | files this one links to |
| `file.backlinks` | list | files linking here — expensive in big vaults and stale until reload; prefer querying `file.links` from the other side |
| `file.embeds` | list | embeds contained in the note |
| `file.properties` | object | all frontmatter at once; likewise not refreshed live |
| `file.file` | file | the file object, for functions that take one |

`this` names the file the base was reached from: the `.base` file itself in
the main pane, the containing note when embedded, and the active file when
the base sits in a sidebar. That is what makes per-note embeds (below)
possible.

## Computed columns: formulas

Formulas are expressions over the three namespaces, evaluated per file:

```yaml
formulas:
  line_total: "price * quantity"
  state_label: 'if(done, "✅", "⏳")'
  price_text: 'if(price, price.toFixed(2) + " dollars")'
  started_on: 'file.ctime.format("YYYY-MM-DD")'
  age_days: "(now() - file.ctime).days"
  due_in: 'if(due_date, (date(due_date) - today()).days, "")'
```

Two behaviours to internalise:

- **Subtracting dates yields a Duration, not a number.** Take `.days`
  (or `.hours`, `.minutes`, `.seconds`, `.milliseconds`) before using the
  result numerically. `(now() - file.ctime).days.round(0)` works;
  `(now() - file.ctime).round(0)` errors, as does dividing the duration
  by milliseconds-per-day first.
- **Guard optional properties with `if()`.** Frontmatter varies per note;
  `date(due_date)` on a note without `due_date` breaks the column for that
  row. The pattern above — test, then compute, else `""` — is the safe
  shape.

Date arithmetic accepts duration strings: `"today() + \"7d\""`,
`"now() - \"1 day\""`, `"now() + (duration('1d') * 2)"`. Unit shorthands
are `y`, `M` (month), `d`, `w`, `h`, `m` (minute), `s`, plus their long
names.

The frequently reached-for functions (`date()`, `now()`, `today()`,
`if()`, `duration()`, `file()`, `link()`) are only the tip; the full
per-type catalogue lives in
[FUNCTIONS_REFERENCE.md](references/FUNCTIONS_REFERENCE.md).

## Presentation: views

| Type | Renders | Notes |
|---|---|---|
| `table` | rows and columns, the default choice | honours `summaries` footers |
| `cards` | one card per file | shows `order` properties on the card face; good for covers |
| `list` | compact list | fewest properties, fastest scan |
| `kanban` | columns | columns come from `groupBy`; see below |
| `map` | points on a map | needs latitude/longitude properties and the Maps community plugin |

### Ordering, grouping, capping

- `order` is the display list, in display sequence. Anything not listed is
  computed (and filterable) but not shown.
- `sort` takes a list of `{property, direction}` entries; the first entry
  is the primary key, later ones break ties. `direction` must be the
  uppercase tokens `ASC` or `DESC` — a lowercase value, or a sort written
  as a bare string, is ignored without any error shown.
- `groupBy: {property, direction}` buckets rows under headings; in a
  kanban view the buckets become columns. `groupOrder` then whitelists and
  sequences the buckets, and a `null` entry admits files lacking the
  property. Without `groupOrder`, every observed value gets a column.
- `limit` caps the rows a view returns.

### Kanban specifics

Obsidian 1.14 or later. A kanban view without `groupBy` has no columns, so
always declare one. Dragging a card rewrites the grouping property in the
note — except when grouping by `file.folder`, where the drag moves the
file itself. Cards can only be dragged (and new cards created from a
column) for Markdown notes, and not at all when grouping by a formula or
any other file property: those groupings are read-only boards.

### Summaries

A view footer or group footer can aggregate a column. Built-in names and
what they accept:

| Name | Input | Meaning |
|---|---|---|
| `Average`, `Min`, `Max`, `Sum`, `Range`, `Median`, `Stddev` | numbers | the obvious statistic (`Range` = max − min) |
| `Earliest`, `Latest` | dates | first / last date |
| `Range` | dates | latest − earliest |
| `Checked`, `Unchecked` | booleans | count of true / false |
| `Empty`, `Filled`, `Unique` | any | count of blank / non-blank / distinct values |

Attach them per view:

```yaml
summaries:
  price: Sum
  formula.line_total: Average
```

Custom aggregates go in the top-level `summaries:` block and receive the
column as `values` (e.g. `'values.mean().round(3)'`); the functions
reference lists the list operations available there.

## Worked examples

### Studio commissions

```yaml
filters:
  and:
    - file.hasTag("commission")
    - 'file.ext == "md"'

formulas:
  days_left: 'if(deadline, (date(deadline) - today()).days, "")'
  late: 'if(deadline, date(deadline) < today() && state != "shipped", false)'
  tier: 'if(fee >= 500, "Major", if(fee >= 100, "Standard", "Small"))'

properties:
  note.state:
    displayName: State
  formula.tier:
    displayName: Tier
  formula.days_left:
    displayName: "Days left"

views:
  - type: table
    name: "Open commissions"
    filters:
      and:
        - 'state != "shipped"'
    groupBy:
      property: state
      direction: ASC
    sort:
      - property: deadline
        direction: ASC
    order:
      - file.name
      - state
      - formula.tier
      - deadline
      - formula.days_left
    summaries:
      fee: Sum

  - type: kanban
    name: "Board"
    groupBy:
      property: note.state
      direction: ASC
    groupOrder: [briefed, in-progress, review, shipped]
    order:
      - file.name
      - deadline
      - fee
```

### Reading shelf

```yaml
filters:
  or:
    - file.hasTag("book")
    - file.hasTag("longread")

formulas:
  minutes_left: 'if(remaining_pages, (remaining_pages * 2).round(0), "")'
  shelf_state: 'if(state == "reading", "📖", if(state == "done", "✅", "📚"))'
  finished_year: 'if(finished, date(finished).year, "")'

properties:
  note.author:
    displayName: Author
  formula.shelf_state:
    displayName: Status

views:
  - type: cards
    name: "On the shelf"
    filters:
      not:
        - 'state == "abandoned"'
    order:
      - cover
      - file.name
      - author
      - formula.shelf_state

  - type: table
    name: "To read"
    filters:
      and:
        - 'state == "queued"'
    order:
      - file.name
      - author
      - pages
      - formula.minutes_left
```

## Using a base from a note

Embed a saved base whole, or one named view of it:

```markdown
![[Studio Commissions.base]]
![[Studio Commissions.base#Open commissions]]
```

Alternatively skip the file and write the base inline in a `base` fence.
The inline form is the right tool for note-relative queries, because
`this` then points at the host note:

````markdown
```base
filters:
  and:
    - file.hasTag("example")
views:
  - type: table
    name: Table
    order:
      - file.name
      - status
```
````

When a base is written inline in a note like this, `this` points at that host note rather than at a standalone `.base` file — which is how note-relative views (for example, everything the current note links to) are built.

## YAML and formula pitfalls

- **Quote anything containing YAML punctuation** (`:`, `#`, `[`, `]`, `{`,
  `}`, `,`, `*`, `&`, `?`, `|`, `- `, `<`, `>`, `=`, `%`, `@`, backtick,
  `!`). `displayName: Status: Active` is a syntax error;
  `displayName: "Status: Active"` is fine.
- **Wrap formulas containing double quotes in single quotes:**
  `label: 'if(done, "Yes", "No")'`, never
  `label: "if(done, "Yes", "No")"`.
- **Undefined formula references fail quietly.** If `order` mentions
  `formula.total` and `formulas:` never defines `total`, the column simply
  never appears. Cross-check the two lists before debugging anything else.
- **Durations are not numbers** — always take a field (`.days`) before
  rounding or arithmetic.
- **Lowercase sort directions are ignored**, silently. `ASC`/`DESC` only.

## Documentation

- Bases syntax: https://help.obsidian.md/bases/syntax
- Functions: https://help.obsidian.md/bases/functions
- Views: https://help.obsidian.md/bases/views
- Formulas: https://help.obsidian.md/formulas
