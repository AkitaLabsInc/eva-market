# Bases functions — grouped by the kind of value they act on

Formulas and filters share one expression language. Methods are called on
a value with dot syntax (`file.ctime.format("YYYY-MM-DD")`); the global
functions below can be called anywhere an expression is expected.

## Globals

| Call | Returns | Purpose |
|---|---|---|
| `date(text)` | date | parse `YYYY-MM-DD HH:mm:ss` (date-only also parses) |
| `duration(text)` | duration | parse a duration string such as `"1d"` or `"2 hours"` |
| `now()` | date | current date and time |
| `today()` | date | current date at midnight |
| `if(cond, a, b?)` | any | `a` when `cond` holds, else `b` (or empty) |
| `min(a, b, …)` / `max(a, b, …)` | number | smallest / largest argument |
| `number(x)` | number | coerce any value to a number |
| `link(path, label?)` | link | build a link value |
| `list(x)` | list | wrap `x` in a list unless it already is one |
| `file(path)` | file | fetch the file object for a vault path |
| `image(path)` | image | value that renders as an image |
| `icon(name)` | icon | a Lucide icon by name |
| `html(text)` | html | render the string as HTML |
| `escapeHTML(text)` | text | escape HTML-significant characters |

## Every value

| Call | Returns | Purpose |
|---|---|---|
| `x.isTruthy()` | boolean | loose boolean coercion |
| `x.isType(kind)` | boolean | is `x` of the given kind? |
| `x.toString()` | text | textual form |

## Dates

Fields: `year`, `month`, `day`, `hour`, `minute`, `second`, `millisecond`.

| Call | Returns | Purpose |
|---|---|---|
| `d.date()` | date | same day, time removed |
| `d.format(pattern)` | text | Moment.js-style formatting, e.g. `"YYYY-MM-DD"` or `"dddd"` |
| `d.time()` | text | time-of-day as text |
| `d.relative()` | text | human relative phrasing ("in 3 days") |
| `d.isEmpty()` | boolean | dates are never empty; always false |

## Durations

Date minus date produces a duration. Its fields read as numbers —
`days`, `hours`, `minutes`, `seconds`, `milliseconds` — and there are no
rounding methods on the duration itself: pull a field out first, then
round that ("`(date(due) - today()).days.round(0)`").

Adding and subtracting duration strings to dates does work directly, and
durations can be scaled: `now() + (duration("1d") * 2)`. Accepted units:
`y`/`year`/`years`, `M`/`month`/`months`, `d`/`day`/`days`,
`w`/`week`/`weeks`, `h`/`hour`/`hours`, `m`/`minute`/`minutes`,
`s`/`second`/`seconds`.

## Numbers

Fields: none beyond the methods. `n.abs()`, `n.ceil()`, `n.floor()`,
`n.round(digits?)`, `n.toFixed(places)` (returns text), `n.isEmpty()`
(true when the number is absent rather than zero).

## Text

Field: `length`.

| Call | Returns | Purpose |
|---|---|---|
| `s.contains(x)` | boolean | substring present |
| `s.containsAll(a, b, …)` | boolean | every substring present |
| `s.containsAny(a, b, …)` | boolean | at least one present |
| `s.startsWith(x)` / `s.endsWith(x)` | boolean | affix test |
| `s.isEmpty()` | boolean | empty or absent |
| `s.lower()` / `s.title()` | text | lower-case / Title Case |
| `s.trim()` | text | strip surrounding whitespace |
| `s.replace(pat, repl)` | text | substitute (pattern may be a regexp) |
| `s.repeat(n)` | text | repeat `n` times |
| `s.reverse()` | text | reversed text |
| `s.slice(a, b?)` | text | substring |
| `s.split(sep, n?)` | list | split into a list |

## Lists

Field: `length`.

| Call | Returns | Purpose |
|---|---|---|
| `l.contains(x)` | boolean | member present |
| `l.containsAll(…)` / `l.containsAny(…)` | boolean | all / any members present |
| `l.filter(expr)` | list | keep items where `expr` holds; `value` and `index` are in scope |
| `l.map(expr)` | list | transform each item; `value`, `index` in scope |
| `l.reduce(expr, init)` | any | fold to one value; `value`, `index`, `acc` in scope |
| `l.flat()` | list | flatten one level of nesting |
| `l.join(sep)` | text | concatenate with a separator |
| `l.reverse()` / `l.sort()` / `l.unique()` | list | reversed / ascending / de-duplicated |
| `l.slice(a, b?)` | list | sub-list |
| `l.isEmpty()` | boolean | no items |

## Files and links

On a file value: `f.asLink(label?)` makes a link; `f.hasLink(other)` tests
for a link to another file; `f.hasTag(t1, t2, …)` tests tags (any match);
`f.hasProperty(name)` tests for a frontmatter key; `f.inFolder(path)`
tests folder containment including subfolders.

On a link value: `l.asFile()` resolves to the file object, and
`l.linksTo(f)` tests whether the link points at `f`.

## Objects and regular expressions

An object (for example `file.properties`) answers `o.isEmpty()`,
`o.keys()`, and `o.values()`. A regexp literal answers
`pattern.matches(text)` — for example
`'/^\d{4}-\d{2}-\d{2}$/'.matches(file.basename)`.
