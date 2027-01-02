---
name: knap
description: Render Markdown from a template plus JSON/CSV data with the Knap CLI — variables, filters, conditionals and loops, YAML frontmatter properties, single-file and batch rendering, and the Defuddle-to-note pipeline. Use it when data should become one note or many.
---

# Knap

Knap fills a Markdown template with structured data. The template owns the
shape of the output; the data owns the values.

## Getting oriented

- `knap --help` confirms the tool is present. Missing: Knap needs
  Node.js 20+, installs with `npm install -g knap`, and can also run
  ad hoc via `npx knap`. Offer the install; do not claim a render
  happened without the tool.
- The language reference ships inside the CLI itself, so consult it
  instead of guessing syntax:

```bash
knap help syntax
knap help filters
knap help filter date
knap help tags
knap help tag for
```

List names first, then ask for one item's signature and examples.

## Rendering one note

Pick **one** template source — a file argument, `-t '<inline template>'`,
or stdin — and **one** data source — `--data file` or `--data-json '<json>'`.
Only one of the two may read from stdin; with `--data -` the data comes
from the pipe and the template must come from a file or `-t`.

```bash
knap render recipe.md --data ingredients.json -o dinner.md
knap render -t '# {{ title | trim }}' --data-json '{"title":"Soup"}'
knap render template.md --data page.json --set 'title=Overridden title'
cat page.json | knap render template.md --data -
```

Rules that matter:

- Data must be a JSON **object**; its top-level properties become the
  template variables.
- `--set key=value` overrides a top-level variable with a literal string.
  For numbers, booleans, arrays, or nested objects, put them in the JSON
  — `--set` cannot express those types.
- Output goes to stdout unless `-o` names a file. `-o` creates missing
  parent folders and overwrites the destination, but only after a
  successful render.
- Failures exit with status 1 and put diagnostics on stderr; warnings may
  still appear alongside successful output, so check stderr before
  declaring success.

## Template essentials

`{{ variable }}` prints a value, `|` chains filters, and `{% … %}` carries
logic such as `{% if %}` and `{% for %}`:

```knap
---
{{ title | yaml_property:"title" }}
{{ servings | yaml_property:"servings" }}
{{ tags | yaml_property:"tags" }}
---
# {{ title | trim }}
{% if author %}
By {{ author }}
{% endif %}

{{ content }}
```

Build frontmatter with the `yaml_property` filter rather than hand-quoting
— it escapes and indents values so the property block stays valid YAML.
Knap supplies its own filters only: it has no Web Clipper variables,
selectors, prompts, or DOM-dependent HTML filters. Anything the template
needs from the page must arrive as data.

Before rendering with real data, a static pass catches template typos:

```bash
knap validate template.md
```

Validation checks syntax, filter names, and static filter arguments. It
knows nothing about your variables or runtime values, so follow it with
an actual render against representative data.

## Defuddle pipeline

Extract a page as JSON and render straight into a note in one pipe.
Defuddle's fields (`title`, `content`, …) become template variables:

```bash
defuddle parse https://example.invalid/article --md --json \
  | knap render template.md --data - -o note.md
```

## Batch rendering

One template, many outputs — one file per CSV row, per element of a JSON
array, or per JSON object in a folder of JSON files:

```bash
knap batch template.md --data dishes.csv --output-dir notes \
  --filename '{{ slug | safe_name }}.md'
```

- `--data dishes.json` renders an array; `--data ./dishes` renders every
  JSON object in that folder. CSV column headers become variable names
  and every value stays a string. Piped input is JSON by default; add
  `--format csv` for piped CSV data.
- `--filename` is a template that must yield exactly one file name
  including its extension — no directory components. Run data-derived
  names through `safe_name`. Omitting it preserves each source JSON
  file's basename, or numbers CSV rows / array elements `1.md`, `2.md`, …
- `--dry-run` validates and prints the output paths without writing.
  Files that already exist need `--overwrite`, dry run included, and two
  inputs producing the same output name is an error even with
  `--overwrite`.
