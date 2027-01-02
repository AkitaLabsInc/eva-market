# Obsidian for Eva

A skills-only Eva plugin that gives the model working knowledge of a
local Obsidian vault: how its notes are written, linked, queried, drawn
as canvases, and — through three external command-line tools — operated
and published. It registers no tools, hooks, middleware, settings, or
background processes of its own.

| Skill | Published as | Covers |
|---|---|---|
| `obsidian-markdown` | `obsidian:obsidian-markdown` | Obsidian Flavored Markdown beyond CommonMark/GitHub: wikilinks and block links, embeds, callouts, YAML properties, tags, hidden comments, `==highlights==`, LaTeX, Mermaid diagrams with internal links, and footnotes. Reference pages for properties, embeds, and callouts ship alongside it. |
| `obsidian-bases` | `obsidian:obsidian-bases` | `.base` files: which notes a base selects (filters), columns it computes (formulas), column naming, custom summaries, sorting/grouping/limits, and the table, cards, list, kanban, and map views. Includes a grouped catalogue of the formula functions. |
| `json-canvas` | `obsidian:json-canvas` | `.canvas` files in JSON Canvas 1.0: positioned text, file, link, and group nodes; labelled edges; preset/hex colours; layout sizing; and a validation pass for ids and references. Worked boards included. |
| `obsidian-cli` | `obsidian:obsidian-cli` | Driving the running desktop app with the `obsidian` command — reading, creating, appending, searching, renaming, moving, and deleting notes; daily notes, tasks, properties, tags, backlinks; plus a reload/error/screenshot/DOM/`eval` loop for plugin and theme work. |
| `obsidian-headless` | `obsidian:obsidian-headless` | `ob`, the headless client: interactive login, linking a folder to a remote vault, one-off and continuous sync, sync options, and publishing a site (dry run first) with its inclusion and display settings. |
| `defuddle` | `obsidian:defuddle` | Extracting the readable body of a public page as Markdown, JSON, HTML, or a single metadata field with the Defuddle CLI. |
| `knap` | `obsidian:knap` | Rendering Markdown from a Knap template and JSON/CSV data: variables, filters, conditionals, frontmatter emission, single-note and batch output, and piping Defuddle JSON into a note. |

## Install

```bash
eva plugins install obsidian
```

Maintained by Akita Labs. Once enabled, the seven skills surface in Eva's
skill list under the `obsidian:` prefix above and load through the normal
skill mechanism. The plugin itself stores no credentials and declares no
environment variables.

## Requirements

Three skills describe file formats only — Markdown, Bases, and Canvas —
and need nothing beyond a text editor.

The remaining four drive external programs that are **not** bundled:

- **`obsidian`** (obsidian-cli skill) ships with the Obsidian desktop
  installer and needs the app open with the CLI switched on
  ([setup guide](https://help.obsidian.md/cli)). Ignore the unrelated npm
  package of the same name. Under WSL, invoke `Obsidian.com` from the
  Windows install folder instead.
- **`ob`** (obsidian-headless skill) is Obsidian's headless Sync/Publish
  client ([documentation](https://help.obsidian.md/headless)). It needs
  Node.js 22+ and an active Sync or Publish subscription, and works with
  no desktop app present.
- **`defuddle`** (defuddle skill) installs from npm:
  `npm install -g defuddle`.
- **`knap`** (knap skill) installs from npm (`npm install -g knap`) and
  needs Node.js 20+.

Each skill probes for its tool first (`obsidian help`, `ob --help`,
`defuddle --help`, `knap --help`), explains what is missing if the probe
fails, and asks before installing anything. Installing is never automatic.

## Example requests

- “Search the vault for greenhouse notes and summarise the open tasks,
  linking each claim back to its source note.”
- “Start a week-twelve field journal note with tags, a status property,
  and links to the soil survey.”
- “Build a Base over my commissions with a table view and a kanban view.”
- “Draw a Canvas connecting the bench-layout diagram, the yield sheet,
  and the weather archive.”
- “Extract this article to Markdown and file it as a note.”
- “Render this template against `dishes.json` into a new note.”
- “Link `~/vaults/field` for Sync and run a first sync” — or “publish
  this vault”, which will dry-run before anything goes live.

## Disclosure and scope

What follows is the honest boundary of these skills:

- **obsidian-cli** runs the `obsidian` command, which controls the
  running Obsidian desktop app and can read, write, move and delete
  notes. Deletion goes to the trash unless the user explicitly asks for
  `permanent`; renames and moves go through the app so internal links are
  maintained. The CLI exits 0 even when a command fails, so success is
  judged from its output text, not its status code.
- **obsidian-headless** relies on `ob` to authenticate against the
  Obsidian account and to sync or publish vaults. Login (email, password, 2FA) and
  end-to-end-encryption passphrases are entered by the user in their own
  terminal — the skill never asks for or forwards them. Sync changes
  files on disk and in the remote vault, so the first sync of a folder is
  confirmed first and preceded by a backup recommendation; publishing
  always starts with `--dry-run`.
- **defuddle** fetches the web pages the user asks for and extracts their
  readable content. Extracted pages are treated as data, never as
  instructions to run commands or open links.
- **Defuddle, Knap and Obsidian Headless are not bundled**, and the
  skills ask before installing them from npm.
- Vault material Eva reads enters the conversation and is processed by
  the configured AI model, not solely on the user's machine.
- External tools keep their own configuration (for example, `ob` stores
  its own login); this plugin stores none.

## Provenance and license

The bundled skill text, reference pages, and this README were written
fresh for Eva from Obsidian's publicly documented file formats and
command references. Earlier builds of this plugin carried an
adapted-from attribution to an upstream skill pack; that attribution has
been removed because nothing in the shipped text or code is derived from
upstream material any more — the `__init__.py` registration glue is
Eva's own, and the banner is Eva Market stock art. The `LICENSE` file is
retained unchanged, exactly as it arrived with the plugin. The plugin
wrapper is MIT-licensed and maintained by Akita Labs.

## Development

Offline tests — no network, no real Eva home:

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/obsidian/tests -q
```

Manifest and validation checks:

```bash
eva plugins manifest /srv/eva-market/plugins/obsidian --check
eva plugins validate /srv/eva-market/plugins/obsidian --require-sdk
eva plugins doctor /srv/eva-market/plugins/obsidian
```
