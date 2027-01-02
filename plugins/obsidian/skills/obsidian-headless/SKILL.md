---
name: obsidian-headless
description: Run Obsidian Sync and Obsidian Publish from a terminal or server with the Headless `ob` command — signing in, linking a local folder to a remote vault, one-off or continuous sync, sync configuration, and publishing a site with dry runs. Use it when there is no desktop app, or the user wants Sync/Publish automated.
---

# Obsidian Headless (`ob`)

`ob` is the command-line face of Obsidian's hosted services. It moves
files to and from the account's remote vault (Sync) and ships a public
site (Publish); it does not open, render, or edit notes. For editing note
files use the obsidian-markdown skill; for driving an open desktop app
use the obsidian-cli skill. The tool is in open beta — documentation at
https://help.obsidian.md/headless.

## Prerequisites and login

- Check `ob --help` first. Missing binary: explain that Obsidian Headless
  needs Node.js 22 or newer, then offer `npm install -g obsidian-headless`
  and wait for the go-ahead. Run `ob <command> --help` before unfamiliar
  commands rather than guessing flags.
- Both Sync and Publish require the matching subscription to be active on
  the account.
- `ob login` prints the signed-in account when a session already exists.
  Otherwise it interactively prompts for email, password, and any 2FA
  code. Those prompts belong to the user, in their own terminal: ask them
  to run `ob login` themselves, never collect the password, and never
  pass one via a `--password` flag to work around the prompt.
  `ob logout` throws the stored credentials away.
- Most commands accept `--json` when machine-readable output is easier to
  consume than the text rendering.

## Targeting a vault folder

Commands act on the vault at the current directory unless `--path` says
otherwise. Always pass `--path` explicitly so the folder in play is never
a guess, and read back a list/status command before anything that changes
remote state.

## Sync lifecycle

> One device, one sync client. Running the desktop app's Sync and
> Headless Sync against the same vault on the same machine produces
> conflicts; pick one per device.

```bash
ob sync-list-remote                                   # vaults on the account, incl. shared
ob sync-list-local                                    # folders already linked here
ob sync-setup --vault "Field Vault" --path ~/vaults/field
ob sync --path ~/vaults/field                         # single pass
ob sync --path ~/vaults/field --continuous            # watch and keep syncing
ob sync-status --path ~/vaults/field
ob sync-unlink --path ~/vaults/field                  # unlink + drop stored credentials
```

- `--vault` names a remote vault by its name or id. To start a brand-new
  remote vault instead: `ob sync-create-remote --name "Field Vault"`,
  adding `--encryption e2ee` for end-to-end encryption or
  `--encryption standard` for the managed variant.
- An end-to-end encrypted vault asks for its encryption password during
  `sync-setup`; that prompt, like login, is the user's to answer.
- `--device-name` labels this machine in the vault's version history —
  worth setting on shared vaults.
- `--continuous` never exits on its own; run it under a supervisor,
  service manager, or background job, not as a blocking foreground call.
- Before the **first** sync of a folder, ask the user and recommend a
  backup of that folder. Sync rewrites files locally and remotely, and
  the first pass is where a mistaken target does its damage.

### Sync configuration

`ob sync-config --path <vault>` with no other flags prints the current
settings. Each flag below changes one facet:

| Flag | Effect |
|---|---|
| `--mode bidirectional\|pull-only\|mirror-remote` | direction policy; `pull-only` discards local edits and `mirror-remote` reverts them, so confirm aloud before setting either |
| `--conflict-strategy merge\|conflict` | how simultaneous edits are resolved |
| `--excluded-folders "Archive,Templates"` | folders left out of sync |
| `--file-types image,audio,video,pdf,unsupported` | which attachment kinds travel |
| `--configs app,appearance,core-plugin` | which settings categories sync |
| `--config-dir <name>` | vault config folder if it is not `.obsidian` |

Pass an empty string (`--excluded-folders ""`) to clear a list option.

## Publishing a site

```bash
ob publish-list-sites
ob publish-create-site --slug field-notes      # serves at publish.obsidian.md/field-notes
ob publish-setup --site field-notes --path ~/vaults/field
ob publish --path ~/vaults/field --dry-run     # preview only
ob publish --path ~/vaults/field --yes         # go live
ob publish-unlink                              # detach vault from its site
```

- Publishing respects the `publish` property: by default only notes
  marked `publish: true` ship. `--all` sends everything and should only
  be used when the user asks for the whole vault.
- Always dry-run first and show the user what would change. Without
  `--yes`, `ob publish` stops to ask for confirmation interactively;
  pass `--yes` only after approval, or for an unattended job the user
  has deliberately set up that way.
- `ob publish-config` (no flags: prints settings) adjusts inclusion with
  `--includes` / `--excludes`.
- `ob publish-site-options` (no flags: prints settings) covers the site
  name, start page, navigation, theme, and display toggles — run
  `ob publish-site-options --help` for the complete list before setting
  any of them.
