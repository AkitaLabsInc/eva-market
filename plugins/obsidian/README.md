# Obsidian for Eva

Native Eva plugin (skills only) that teaches Eva to work with notes, linked pages, and canvases in
a local Obsidian vault. Seven bundled skills cover Obsidian Flavored Markdown, Bases, JSON Canvas,
the Obsidian CLI, Obsidian Headless (Sync and Publish), Defuddle web extraction, and Knap templates.

| Skill | Published as | What it does |
|---|---|---|
| obsidian-markdown | `obsidian:obsidian-markdown` | Write Obsidian Flavored Markdown: wikilinks, embeds, callouts, properties, tags, comments, highlights, LaTeX, Mermaid, and footnotes. Ships references for properties, embeds, and callouts. |
| obsidian-bases | `obsidian:obsidian-bases` | Create and edit `.base` files: filters, formulas, summaries, sorting, and table, cards, list, map, and kanban views. Ships the full functions reference. |
| json-canvas | `obsidian:json-canvas` | Create and edit `.canvas` files (JSON Canvas 1.0): text, file, link, and group nodes, edges, colors, layout, and validation. Ships worked examples. |
| obsidian-cli | `obsidian:obsidian-cli` | Drive the running Obsidian desktop app through the `obsidian` command: read, create, search, rename, move, and delete notes; tasks, properties, tags, backlinks, daily notes; plugin/theme development (reload, errors, screenshots, DOM, eval). |
| obsidian-headless | `obsidian:obsidian-headless` | Sync and publish vaults from the command line with `ob` (Obsidian Headless): login, sync setup/status/config, publish dry-run and publish, site options. |
| defuddle | `obsidian:defuddle` | Extract clean Markdown (or JSON/metadata) from public web pages with the Defuddle CLI. |
| knap | `obsidian:knap` | Render Markdown from templates and JSON/CSV data with the Knap CLI: variables, filters, logic, frontmatter properties, batch rendering, and the Defuddle pipeline. |

## Install

```bash
eva plugins install obsidian
```

The plugin is official and maintained by Akita Labs. It declares no environment variables,
settings, tools, hooks, middleware, or background processes — it only ships the seven skills. Once
enabled, the skills appear as `obsidian:<skill>` in Eva's skill list and are available to the model
through the normal skill loader.

## Requirements

The Markdown, Bases, and Canvas skills describe file formats only and need no extra tools.

The other skills run external commands when Eva uses them. None of those tools is bundled with
this plugin:

- **obsidian-cli** runs the `obsidian` command, which ships with the Obsidian installer; it needs
  the Obsidian desktop app installed, running, and with the CLI turned on
  ([setup](https://help.obsidian.md/cli)). Do not install the unrelated npm package `obsidian-cli`.
  On WSL, use `Obsidian.com` from the Windows install folder.
- **obsidian-headless** runs `ob` (Obsidian Headless, open beta), which needs Node.js 22 or later
  and an active Obsidian Sync or Publish subscription ([docs](https://help.obsidian.md/headless)).
  It works without the desktop app.
- **defuddle** runs the Defuddle CLI from npm (`npm install -g defuddle`).
- **knap** runs the Knap CLI from npm (`npm install -g knap`) and needs Node.js 20 or later.

Each skill checks availability first (`obsidian help`, `ob --help`, `defuddle --help`,
`knap --help`) and explains the dependency, asking before installing a missing npm package. The
plugin never installs anything on its own.

## What Eva can do with it

- "Search my vault for project notes and summarize their open tasks with links to the sources."
- "Create a note in the vault with a summary, related-note links, and a status property."
- "Create a reading list Base with table and card views from the books in my vault."
- "Make a Canvas connecting the main ideas in these notes."
- "Extract this public article into Markdown and save it as a note."
- "Render my Knap template with this JSON data into a new note."
- "Set up Obsidian Sync for `~/vaults/research` and sync it" or "publish this vault" (needs a
  subscription; the skills confirm and prefer a dry run first).

## Disclosure and scope

- **obsidian-cli** runs the `obsidian` command, which controls the running Obsidian desktop app and
  can read, write, move, and delete notes. `delete` moves a note to the trash unless the user asks
  for `permanent`; `rename` and `move` are used instead of filesystem moves so Obsidian updates
  links. The CLI exits 0 even when a command fails, so the skill reads its output before reporting
  success.
- **obsidian-headless** runs `ob`, which signs in to the Obsidian account and syncs or publishes
  vaults. `ob login` prompts for email, password, and a 2FA code, so the skill asks the user to run
  it in their own terminal and never asks for or passes the password. Sync and publish change files
  on this device and in the remote vault: the skill asks before the first sync, recommends backing
  up the vault folder, and runs `ob publish --dry-run` before publishing.
- **defuddle** fetches the public web page the user asks for and extracts its readable content.
- **Defuddle, Knap, and Obsidian Headless are not bundled**, and the skills ask before installing
  them from npm.
- Vault content the user asks about enters the conversation and is processed by the AI model in
  use, not only on the user's computer.
- This plugin contains **skills only**, with no MCP server, hooks, or background processes.

No environment variables or credentials are stored by the plugin. External tools keep their own
configuration (for example, `ob` stores its own login).

## Credits and license

The skills are adapted from Obsidian's MIT-licensed
[obsidian-skills](https://github.com/obsidianmd/obsidian-skills), © 2026 Steph Ango (@kepano), and
their Markdown is kept unchanged apart from packaging into this plugin. `LICENSE` is the original
MIT license text. This Eva plugin wrapper is maintained by Akita Labs under MIT.

## Development

Offline SDK tests (no network, no real Eva home):

```bash
cd /srv/eva-agent
uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/obsidian/tests -q
```

Validation:

```bash
eva plugins manifest /srv/eva-market/plugins/obsidian --check
eva plugins validate /srv/eva-market/plugins/obsidian --require-sdk
eva plugins doctor /srv/eva-market/plugins/obsidian
```
