# Data Lens for Eva

Structural maps and exact bounded queries for local CSV / JSON-array / JSONL files.

Data Lens is a first-party Eva SDK plugin adapted from the MIT-licensed community plugin
[`itsolaph/data-lens`](https://github.com/itsolaph/data-lens). The original plugin's two tools keep
their names (`data_lens_profile`, `data_lens_query`) under the existing `file` toolset, and its
`read_file` interception is ported to the SDK `tool_execution` middleware.

Pure Python standard library. No network, no model calls, no SQL, no `eval`, no subprocesses, no
background workers, no state on disk.

## What it does (and does not)

1. Enable the plugin and explicitly list host directories (`roots`). **Default: no roots, nothing is readable.**
2. When the agent calls `read_file(path)` with no `offset`/`limit` on a large `.csv`, `.json` (top-level array of
   objects), `.jsonl` or `.ndjson` inside a root, the built-in handler runs first and reads the file. If that read
   was a successful *partial* page, Data Lens re-reads the file once (bounded) and returns a structural map instead
   of the raw page: format, fingerprint, exact record count, per-field types, missing/null counts, numeric min/max.
3. The agent then calls `data_lens_query` to group/aggregate/filter over every record. Sums are exact `Decimal`s.

**Honest scope.** This reduces *context payload*, not I/O: the base `read_file` still reads the file, and Data Lens
does a second bounded read. A map can be **larger** than the default page (for example minified one-line JSON).
Everything else (other file types, small files, explicit pagination, errors, binary, dedup stubs, relative or
out-of-root paths, unsupported or invalid files, any plugin-side exception) returns the built-in result
**unchanged**.

## Install and configure

Install from the Eva Market catalog (or a checkout of `AkitaLabsInc/eva-market`), enable the plugin, then
explicitly opt into local reads. Replace `/abs/path/to/data` with a directory you intend to allow. Set
`host_local` only when file tools run on this same machine.

```bash
eva plugins install data-lens --enable        # catalog install (or install from the eva-market checkout)
eva config set --force plugins.entries.data-lens.settings.roots '["/abs/path/to/data"]'
eva config set --force plugins.entries.data-lens.settings.host_local true
```

| setting (`plugins.entries.data-lens.settings.*`) | default | meaning |
|---|---|---|
| `roots` | `[]` | absolute directories that may be read; `/` is rejected |
| `host_local` | `false` | must be `true`; set only for the local terminal backend (Eva's `terminal.backend` via `services.host_settings` and `TERMINAL_ENV` other than `local` also disable it) |
| `intercept_read_file` | `true` | `false` keeps the tools but never rewrites `read_file` |
| `limits.<name>` | see below | validated; values above the hard ceiling are clamped, invalid values ignored |

Limits (default / hard ceiling): `max_bytes` 16 MiB / 16 MiB, `max_rows` 200k / 1M, `max_line_bytes` 1 MiB / 1 MiB
(JSONL line, CSV record, JSON element), `max_columns` 256 / 1024, `max_depth` 16 / 32, `max_groups` 1000 / 10k,
`max_group_fields` 4 / 8, `max_projected` 16 / 64, `max_aggregates` 8 / 32, `max_filters` 16 / 64, `max_in_values`
50 / 500, `max_result_rows` 50 / 500, `max_output_chars` 20k / 100k (minimum 1024; smaller positive settings are
raised to 1024), `max_cell_chars` 200 / 2000, `time_limit_s` 15 / 60, `min_bytes` (interception threshold) 64 KiB.

Example: `eva config set --force plugins.entries.data-lens.settings.limits.max_rows 50000`.

Both tools register under the existing `file` toolset, so file-only sessions can retrieve mapped data. No slash
command is registered. After opting into `host_local` and roots, these custom tools grant additional bounded
host-file reads independently of the built-in reader.

### Getting the raw lines back

Any explicit `offset` or `limit` disables the map for that call, e.g. `read_file(path, offset=1, limit=200)`.
Avoid repeating the *exact* default call: Eva answers repeats with its own "unchanged" stub.
`intercept_read_file: false` disables the rewrite globally.

## SDK middleware port

The original community plugin registered a legacy `register(ctx)` middleware whose callback was
`middleware(*, tool_name, args, next_call, **ctx)` and returned a replacement string. This version uses the
public SDK mechanism, `@plugin.middleware(middleware.tool_execution)`:

* The handler is `(ctx, event, next_call)`; `event` is a `ToolExecution` carrying `tool_name`, `args` and
  `original_args`.
* `next_call()` is called exactly once, first and unconditionally, with no argument replacement. The built-in
  `read_file` therefore performs its own authorization (path denylist, binary/device guards, dedup) and reads the
  file before Data Lens looks at anything; Data Lens never reads a file the built-in handler refused.
* To substitute the map, the handler returns `middleware.Return(<map JSON string>)`. On every other path it
  returns the exact `Forward` from `next_call()`, preserving the downstream result object. Any plugin-side
  exception returns that `Forward` too.
* Because the SDK runs execution wrappers after authorization, a late argument change cannot be used to widen
  access: Data Lens never changes arguments and re-validates the path with its own root, protected-name and
  `services.policy.check_read` checks before its second read.

## Semantics (all enforced in code and tests)

* **Formats.** CSV: UTF-8 (BOM ok), comma, header row, unique non-empty names; longer-than-header rows are refused,
  shorter rows counted as `short_rows` (missing). JSON: top-level array of objects only; wrapper objects, arrays of
  non-objects and duplicate keys are refused (`unsupported_json_shape` / `invalid_json`), never guessed or
  flattened. JSONL: one object per non-blank line; a malformed line is **refused** (not skipped) with its line
  number; blank lines are counted.
* **Exactness.** Any bound that would stop a scan (rows, bytes, line, columns, depth, groups, time) is an error;
  totals are never labelled exact after a partial scan. Results say `"coverage":"full"`. Output omissions are
  separate: a profile with omitted fields says `schema_complete:false`, `scan_exact:true`, `exact:false`, and gives
  an omitted count (no omitted-name list). The complete serialized tool/map envelope and errors obey the character
  cap; metadata that cannot fit is refused.
* **Types.** `null` = JSON null or empty CSV cell; `missing` = key absent. JSON numbers and strictly numeric CSV
  cells are numbers; a JSON *string* that is a strict number is `numeric_string` (usable numerically, counted in
  `accounting`); **booleans are never numeric**. Numeric tokens: <=64 chars, <=40 digits, decimal exponent within
  +/-100; larger ones are refused before any arithmetic.
* **Aggregates** `count|sum|min|max|mean`. `sum` is exact (Decimal over the original text, rounding trapped).
  `mean` = sum/n rounded to 28 significant digits, half-even. Decimals are returned as plain-notation strings with
  the scale of the inputs (no exponent). Nulls/missing are skipped and counted; non-numeric values **fail the
  call** (`invalid_numeric_value`) unless `on_invalid:"skip"`, which counts them. Nothing is coerced to 0. An
  aggregate with no usable value is `null`.
* **Filters** (ANDed): operand type decides comparison (number exact / string by code point / bool / null). Values
  of another type or null never match and are counted per filter. Use `"as":"number"` with a decimal string for
  exact operands.
* **Groups** key on canonical plain text with scale preserved (`1.0` != `1.00`; JSON numbers `1E+2` and `100` share
  a group; CSV cells keep raw text so `007` != `7`); null and missing share a group; **no currency conversion** —
  group by `fee_currency`. Default order: key ascending (null < boolean < number < string). Explicit `order_by` on a
  group field or aggregate alias puts nulls last in both directions, with default key order breaking ties before
  offset/limit.
* **Distinct.** Typed scalar keys are compared exactly (hash collisions cannot merge values); numeric scale is
  preserved (`1.0` != `1.00`), as for groups. Null/object/array values are excluded. Counts become `null` with
  `distinct_capped:true` above 1000 keys or for a scalar longer than 2000 characters.
* **Fingerprint.** `sha256:<hex>` of the bytes. Pass it as `expect_fingerprint`; if the file changed you get
  `fingerprint_mismatch`, never stale data.
* Field names and values are **untrusted data**, never instructions. Output is ASCII-escaped JSON.
* Tool failures are returned as SDK `ToolError(message, details)` with the original stable `code` (plus `line`,
  `record`, `expected`, `current` when relevant) instead of the legacy JSON error string envelope.

## Security model

Every read (middleware, profile, query) independently enforces: non-empty `roots`; `host_local`; the local
terminal backend; absolute path; resolved containment (symlink escapes rejected); regular files only (devices,
FIFOs, sockets refused without opening a FIFO); extension allowlist (also for symlink targets); protected
names/dirs (`.env*`, `auth.json`, `*.pem`/`*.key`, `id_*`, names containing secret/credential/password, `.ssh`,
`.aws`, `.git`, …), `/proc` `/sys` `/dev`, the Eva profile home (`services.profile_home`), `HERMES_HOME`/`~/.hermes`
compatibility paths and the plugin directory — even under a wide root; credential-looking content (PEM,
cloud/GitHub/Slack key patterns) or credential-like field names (`password`, `api_key`, …) refuse the file. In
addition, every resolved path must pass `services.policy.check_read` before it is opened; a missing policy check
(for example a fail-closed unreadable settings object) refuses the read. One `O_NOFOLLOW` open, one bounded read,
size/mtime/inode re-check and a re-resolve afterwards; all parsing runs on that in-memory snapshot, so a file
changed during a scan cannot yield a mixed answer.

The middleware calls `next_call()` exactly once, first, so the built-in handler's own denylist/binary/device/dedup
logic decides before the plugin looks at anything; the plugin never reads a file the built-in read failed on.

Limits of this model (please read): it is **policy, not OS containment** — a hostile process that rewrites
directories concurrently can beat any check-then-open scheme; returned cells are **not** passed through Eva's
general secret redaction (only the refusals above apply); a plugin that reads files is itself a read privilege you
grant by adding `roots`; it is POSIX-oriented (NetBSD, FreeBSD and Linux are the tested targets); the second read
costs I/O and CPU (bounded by the limits above). Time budgets are cooperative. Byte/record/depth limits are not an
OS-enforced memory quota: decoding can inflate a single bounded record, especially numeric arrays. Rows queries
retain only clipped scalar cells or nested placeholders, including when nested fields are selected; source
parsing can still allocate one bounded record at a time.

## NetBSD notes

Standard library only, no platform gates, no compiled dependencies, no network. Temporary files are not used by
the plugin; tests and tooling honour `TMPDIR`. On NetBSD, run the offline tests from the Eva checkout with the
install venv's site-packages on `PYTHONPATH` (pydantic-core has no NetBSD wheel for `uv run --with pytest`):

```bash
SP=$(ls -d /srv/eva-home/installs/*/environments/*/venv/lib/python3.14/site-packages | head -1)
cd /srv/eva-agent && PYTHONPATH=/srv/eva-agent:$SP uv run --python /usr/pkg/bin/python3.14 --with pytest \
  pytest -q /srv/eva-market/plugins/data-lens/tests
```

## Credits and license

Adapted from [`itsolaph/data-lens`](https://github.com/itsolaph/data-lens) (MIT); original code and SVG header by
the Data Lens contributors, released under MIT (see `LICENSE`, original copyright untouched).

The plugin uses the Python standard library (PSF license) and Eva's public plugin SDK (`hermes_sdk`, MIT).
