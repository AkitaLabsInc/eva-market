---
name: obsidian-cli
description: Operate a running Obsidian desktop instance through its `obsidian` command — reading, creating, searching, renaming, moving and deleting notes, tasks, properties, tags, backlinks, daily notes, and a develop/reload/debug loop for plugins and themes. Use it when the job is to act on a vault via the live app.
---

# The Obsidian CLI

The `obsidian` command talks to the desktop app that is already open; most
operations need that app running. Full documentation lives at
https://help.obsidian.md/cli and `obsidian help` prints the current
command list, so treat the help output — not memory — as the catalogue.

## Getting started

- `obsidian help` returning output proves the command is on PATH. If it is
  missing, point the user at the CLI setup page above. The binary ships
  with the Obsidian installer; there is an unrelated npm package also
  called `obsidian-cli` — installing that does not provide this command.
- "Cannot find Obsidian" usually means the app is closed. Ask for it to be
  opened, then retry. Inside a sandbox the same message can instead mean
  the sandbox refused the CLI's local socket.
- On WSL the working entry point is `Obsidian.com` from the Windows
  install directory. `Obsidian.exe` launches but swallows output, so
  commands appear to do nothing.
- The CLI reports failure in its **output text**, still exiting 0. Read
  every result before telling the user something succeeded.
- Quote arguments for your shell, and always pass note bodies as literal
  argument values — never interpolated shell syntax the user did not
  intend as code.

## Argument grammar

Two shapes:

```bash
obsidian create name="Week 12 notes" content="# Week 12" open overwrite
```

- `key=value` parameters carry values; quote anything containing spaces.
- Bare words are boolean flags: `open` shows the file afterwards,
  `newtab` opens it in a fresh tab instead of reusing one, `overwrite`
  permits replacing an existing file. There is no `silent` flag; opening
  only happens when `open` is given.
- Output switches (`--copy`, `--json`, `--md`, `--tsv`, `--csv`) are only
  honoured **after** the command name. Leading theline with one makes the
  CLI treat the switch itself as the command (`Command "--copy" not
  found`). The safe order is: optional `vault=` first, command, its
  parameters, then any `--` switch last. Several list commands also
  accept a `format=` parameter.

### Choosing the vault and the file

Most commands accept two selectors for the target file:

- `file=<name>` resolves the way wikilinks do — by note name, extension
  optional for Markdown, required otherwise (for example
  `file="Field Experiments.base"`). Aliases do not resolve here either.
- `path=<vault-relative/path.md>` is exact.

With neither, the active file is targeted. With no `vault=`, the vault
containing the current directory wins, then the most recently focused
vault. `vault=<name>` only registers as the **first** parameter — placed
later it is ignored:

```bash
obsidian vault="Field Vault" search query="germination"
```

If the user works in several vaults and the target is ambiguous, ask
which one before writing anything.

### Two content traps

1. In `content=`, the sequences `\n` and `\t` become a newline and a tab.
   Every occurrence is converted with no escape hatch, so LaTeX such as
   `\theta` or a Windows path like `C:\notes` arrives corrupted. For
   bodies containing backslashes — or longer than roughly 4 KB — write
   the file directly instead of using `content=`.
2. A dot in a `name=` is read as the start of the extension. Names that
   legitimately contain dots need the extension spelled out:
   `create name="Harvest 2027.01.09.md"`, `move to="Archive 2027.01/Note.md"`.

## Everyday operations

```bash
obsidian read file="Field Journal"
obsidian create name="Week 13 notes" template="Journal entry"
obsidian create name="Week 13 notes" content="# Week 13" open
obsidian append file="Field Journal" content="Bench three watered."
obsidian search query="germination" limit=10
obsidian daily:read
obsidian daily:append content="- [ ] Order pump seals"
obsidian tasks daily todo
obsidian property:set name="status" value="ongoing" file="Field Journal"
obsidian tags sort=count counts
obsidian backlinks file="Field Journal"
```

Working notes:

- `create … template=…` fills the note from a vault template and takes
  the place of `content=`.
- Add `total` to list-style commands when a count is all you need.
- Rename and move through `obsidian rename` / `obsidian move`, never
  `mv`: the app updates internal links to the file. If the vault setting
  "Automatically update internal links" is off, Obsidian shows a dialog
  and the command blocks until someone answers it — expect the pause.
- `delete` sends the file to the trash. Add `permanent` only when the
  user explicitly asked for irreversible removal.
- Prefer `create`/`append` for writing note text. Reserve `eval` (below)
  for inspection, not mutation.

## Plugin and theme development loop

Capture console output once with `obsidian dev:debug on`, then iterate:

1. Reload the plugin under development:
   `obsidian plugin:reload id=my-plugin`
2. Read any captured errors and fix before continuing:
   `obsidian dev:errors`
3. Look at the result — a screenshot (saved to a temp file whose path is
   printed, or into the vault with a relative `path=`), or the DOM:
   `obsidian dev:screenshot`
   `obsidian dev:dom selector=".workspace-leaf" text`
4. Sweep the console for warnings: `obsidian dev:console level=error`

Supporting developer commands, all discoverable via `obsidian help`:

```bash
obsidian eval code="app.vault.getFiles().length"                 # run JS in the app
obsidian dev:css selector=".status-bar" prop=background-color
obsidian dev:mobile on                                          # mobile emulation toggle
```

`eval` runs arbitrary JavaScript with the app's privileges. Reach for it
to inspect state; use the dedicated commands above for anything that
changes files, so link maintenance and prompts keep working.
