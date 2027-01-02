# Callouts — highlighted blocks in reading view

A callout is a blockquote whose first line carries a bracketed type token.
Obsidian restyles that blockquote with an icon, a colour, and a heading.

## Anatomy

```markdown
> [!warning] Water pressure dropping
> The north line lost pressure at noon.
```

- `[!warning]` picks the kind.
- Text after the token replaces the default heading.
- Omit the heading text for a title-only callout with no body lines.

## Foldable callouts

Append `-` to start folded, `+` to start expanded; the reader can toggle
either way afterwards.

```markdown
> [!question]- Open question — folded
> Did the second bed get the same feed mix?

> [!question]+ Open question — expanded
> Did the second bed get the same feed mix?
```

## Nesting

Quote a callout inside another by adding one more `>` level:

```markdown
> [!question] Outer callout
> > [!note] Inner callout
> > Nested content
```

## Built-in kinds

The type token also accepts the aliases in the middle column; Obsidian
normalises them to the canonical kind.

| Kind | Also accepted | Look |
|---|---|---|
| `note` | — | blue, pencil |
| `abstract` | `summary`, `tldr` | teal, clipboard |
| `info` | — | blue, info mark |
| `todo` | — | blue, checkbox |
| `tip` | `hint`, `important` | cyan, flame |
| `success` | `check`, `done` | green, tick |
| `question` | `help`, `faq` | yellow, question mark |
| `warning` | `caution`, `attention` | orange, warning sign |
| `failure` | `fail`, `missing` | red, cross |
| `danger` | `error` | red, bolt |
| `bug` | — | red, bug |
| `example` | — | purple, list |
| `quote` | `cite` | grey, quotation mark |

## Registering your own kind

Custom kinds are a CSS concern. A snippet (in the vault's snippets folder,
then enabled) keys off the `data-callout` attribute Obsidian stamps on the
block:

```css
.callout[data-callout="fieldnote"] {
  --callout-color: 74, 222, 128;
  --callout-icon: lucide-sprout;
}
```

With that in place, `[!fieldnote]` works anywhere a built-in kind would.
