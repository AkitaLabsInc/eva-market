# MyFolks for Eva

Adapted from [fresfrida/myfolks](https://github.com/fresfrida/myfolks) (MIT, © 2026 fresfrida) as a
first-party Eva SDK plugin. The original `LICENSE` is kept unchanged.

MyFolks gives Eva persistent, exact memory about the people in your life: addresses, birthdays,
allergies, a friend's child's name. Saving and recall are deterministic code and never call a model,
so answers are word for word, carry when and where each line was saved, and keep working when the
model is down. Your address book is never modified.

| | |
|---|---|
| **Surfaces** | `/myfolks` and `/contacts` slash commands (CLI, TUI, Desktop chat, messaging), optional `myfolks_contacts` agent tool (off by default), `eva myfolks …` CLI, JSON API routes under `/plugins/myfolks`, wake word in chat apps |
| **Storage** | One SQLite database per Eva profile, encrypted at rest with AES-256-GCM, decrypted only in memory (`store.enc` under `services.data_dir`, i.e. the profile's `plugin-data/myfolks`) |
| **Model calls** | None in saving, recall, search, import or sync. Optional AI tool, off by default |
| **Network** | None, unless you run `/myfolks sync`: then Google People API, read-only, through Eva's OAuth grant for `myfolks:google` |
| **Dependencies** | Python standard library plus `cryptography` (see [Dependencies and BSD](#dependencies-and-netbsd--freebsd--adamantium)) |
| **License** | MIT |

## Quick start

1. Install the plugin in Eva (from the market/repo or a local checkout).
2. Set up in your own terminal:
   ```bash
   eva myfolks setup
   ```
   It shows a recovery code **once**. Keep it somewhere safe.
3. Bring your people in: `eva myfolks import <file>` (vCard/CSV) or `/myfolks sync` after
   [Google setup](#sync-google-contacts).
4. Use it in any chat: `/myfolks remember Priya is allergic to peanuts`, then `/myfolks Priya allergy`.
   In chat apps you can also start a message with the wake word: `myfolks remember Priya is allergic to peanuts`.

## User guide

Start with `/myfolks` or `/contacts`, then use plain words. Every word in a row works in place of
the bold one.

| To | Words | Example |
|---|---|---|
| Ask | any question, or just a name | `/myfolks what's Priya's dog called?` |
| Save | **remember**, save, keep, note, add | `/myfolks remember Priya is allergic to peanuts` |
| Fix | **fix**, change, edit, correct, update | `/myfolks fix Priya`, then `/myfolks fix Priya 2 likes green tea` |
| Delete | **forget**, delete, remove | `/myfolks forget Priya`, or one line: `/myfolks forget Priya 2` |
| Undo | **undo** | `/myfolks undo` |
| Get | **get** | `/myfolks get Priya allergy` (same lookup, verb form) |
| List | **list** | `/myfolks list` (owner only; names of everyone saved) |
| Connect | **link** | `/myfolks link Priya dog Biscuit` |
| Bring people in | **sync**, **review** | `/myfolks sync`, `/myfolks review` |
| See changes | **history**, changes | `/myfolks history Priya` |
| Hide from chat | **hide**, unhide | `/contacts hide Priya 2` (terminal/API only) |
| Help | **help** | `/myfolks help` |

Use double quotes for a full name: `/myfolks remember "Priya Sharma" likes tea`. A saved person's
exact name wins over a verb (`Will`, `Mark`, `Note`).

### Plain-words behaviour kept from the original

- Answers are the saved words, with their date label and source (`today · Telegram`); nothing is
  paraphrased. Search uses deterministic character trigrams, no embeddings and no model.
- Only an exact name or alias opens a card; a close spelling asks "Did you mean …?" and shows no
  details until chosen. A statement that finds nothing offers the copyable "remember …" command
  instead of saving on a guess.
- Once contacts have been imported or synced, saving a brand-new person asks first (or use
  `/myfolks remember --new Name fact`).
- Delete closes a record instead of erasing it; history and undo keep working.
- Linking as you save: when the saved words are exactly one of `dog's name Ollie` /
  `dog's name is Ollie` / `dog is Ollie` / `dog Ollie` and the name belongs to one card or nobody
  yet, MyFolks links it without asking.
- On Telegram-like surfaces saved words are bolded and values are protected exactly as before.
- Every change is one undoable group; an import/sync is one undo across its batches.

## Owner-only access and sharing

- **Local surfaces** (`cli`, `tui`, `local`, `desktop`, `gui`) are the owner.
- **Messaging surfaces** work only in a **private chat** (`chat_type == "dm"`, a sender ID, not a
  bot). Group chats, channels and threads are refused for everyone, including the owner.
- On messaging, the sender must be linked as the owner:
  - `eva myfolks pair` prints a one-time code; send `/myfolks pair <code>` in a private chat with
    the bot within 10 minutes. Only a hash of the code is stored.
  - Or list owners explicitly in the `owner_people` setting as `platform:sender-id` entries, e.g.
    `telegram:12345`.
- **Sharing:** `shared_people` accepts `platform:sender-id:read|add` entries. `read` may look up
  people by name (never browse, open `#number` cards, see history, or change anything); `add` may
  also save lines. Shared users cannot edit, delete, undo, review, sync, hide or use the AI tool.
  Sharing works only in private chats and only for the exact platform listed.

**Behaviour change from the Hermes plugin:** the original also treated the *sole allowed gateway
user* as owner automatically. Eva's SDK context exposes the sender, chat type and platform but not
the gateway allowlist, so that shortcut is not available; an unlinked messaging sender is refused
rather than trusted. Link the owner once with `eva myfolks pair` (or `owner_people`). Local
terminals and Desktop chat are unaffected.

## Commands

### Slash commands

`/myfolks` and `/contacts` are identical. The `myfolks` wake word in chat apps is rewritten by the
`pre_gateway_dispatch` hook to `/contacts …`, so it runs as a normal slash command and never reaches
the model.

### CLI: `eva myfolks …`

| Command | What it does |
|---|---|
| `eva myfolks setup` | Create the encrypted store and show the recovery code once (own terminal only) |
| `eva myfolks recover` | Re-open the store on this computer with the recovery code |
| `eva myfolks pair` | Make a one-time code to link your messaging account as owner |
| `eva myfolks import <file>` | Import a vCard (2.1/3.0/4.0) or Google/Outlook CSV file |
| `eva myfolks backup [--output PATH]` | Write an encrypted `.mfbk` backup protected by a passphrase |
| `eva myfolks restore <file>` | Load an encrypted backup (asks for recovery code; `REPLACE` if contacts exist) |
| `eva myfolks export <file>` | Write an unencrypted JSON copy after typing `EXPORT` |
| `eva myfolks sync [off]` | Same as `/myfolks sync` / `/myfolks sync off` |
| `eva myfolks login [--client-id ID --client-secret SECRET --no-browser]` | Save your Google OAuth client and sign in (`eva auth add myfolks:google` also works) |
| `eva myfolks status` | Show Google sign-in status |
| `eva myfolks logout` | Remove MyFolks's Google grant from this profile |

`setup`, `pair`, `import`, `backup`, `restore` and `export` require a real interactive terminal
(`eva`'s plugin host checks `CliContext.interactive`; `getpass`/stdin are never read from a
captured stream). `backup`, `restore`, `export` and `pair` also ask for the recovery code, typed
privately, before doing anything. `restore` over existing contacts asks you to type `REPLACE`.

### JSON API routes

Mounted under `/plugins/myfolks` on Eva's API server (the host checks API-key access; contact text
travels only in request/response bodies). They are the backend of the old Desktop page:

| Method | Path |
|---|---|
| GET | `/status` |
| POST | `/setup` (returns the recovery code once) |
| POST | `/find` (`{"query": "..."}`) |
| GET | `/cards/{card_id}` |
| POST | `/cards/{card_id}/lines` (`{"text": "..."}`) |
| POST | `/cards/{card_id}/delete` |
| POST | `/lines/{line_id}/delete` |
| POST | `/lines/{line_id}/edit` (`{"text": "..."}`) |
| POST | `/people` (`{"name": "...", "first_detail": "...", "choice": null}`) |
| POST | `/cards/{card_id}/rename` (`{"name": "..."}`) |
| POST | `/undo` (`{"change_id": N}` — only while it is still the latest change) |
| POST | `/lines/{line_id}/hidden` (`{"hidden": true|false}`) |
| GET | `/review` |
| POST | `/review/{item_id}` (`{"action": "merge"|"keep", "card_id": N}`) |

## The encrypted store

- One encrypted file per Eva profile: `store.enc` in `services.data_dir`
  (`<profile>/plugin-data/myfolks/`), with a `0800`-mode folder, `0600` store and `0600` device key.
- AES-256-GCM over the whole SQLite database (in-memory SQLite, decrypted only while a command
  runs, plaintext never written to disk). The data key is wrapped by a random device key
  (`device.key`, or the OS keychain only if Python's `keyring` resolves to a real OS backend) and by
  the recovery code through scrypt (N=2^15). The recovery code is shown once and never stored.
- The last 7 encrypted versions (`versions/`) are kept; replacement is atomic (temp + fsync +
  rename).
- The format (`MFLK` v1, `MFBK` v1 backups, SQLite schema v3) is unchanged from the original, so
  existing stores and backups open with this plugin as long as `store.enc`/`device.key` are in the
  plugin data directory.
- `eva myfolks backup` writes `~/myfolks-backup-<timestamp>.mfbk` by default (or `--output`), sealed
  with scrypt (N=2^17) and AES-256-GCM under a passphrase you choose (at least 8 characters).
  `export` writes plaintext JSON only after typing `EXPORT`.

## Import your contacts

```bash
eva myfolks import <file>
```

Takes vCard 2.1/3.0/4.0 and Google/Outlook CSV exports. Exact normalized phone or email matches
merge into the existing card; similar names go to `/myfolks review` instead of merging; a contact
matching a deleted person by phone/email/exact name is skipped. Imported text is stored as data and
never interpreted as instructions. The whole import is one undo.

## Sync Google contacts

```text
/myfolks sync
```

Brings in Google Contacts read-only (names, phone numbers, emails, birthdays). `eva myfolks sync`
does the same in the terminal. Nothing contacts Google until the owner runs sync.

Set it up once:

1. In the [Google Cloud console](https://console.cloud.google.com), create a project, enable the
   **People API**, configure the OAuth consent screen, and create an OAuth client of type
   **Desktop app**.
2. Save its client ID and secret as `MYFOLKS_GOOGLE_CLIENT_ID` / `MYFOLKS_GOOGLE_CLIENT_SECRET`:
   ```bash
   eva myfolks login --client-id <id> --client-secret <secret>
   ```
   (They are stored in your profile's `.env`; `eva auth add myfolks:google` reads the same
   declared OAuth client.)
3. Send `/myfolks sync`.

The plugin declares `oauth: [{id: google, hosts: [people.googleapis.com], scopes:
[contacts.readonly]}]` in `plugin.yaml`; every request goes through
`services.oauth.request("google", "GET", …)`. Eva attaches, refreshes and retries the token; the
plugin never sees or stores it. Failure replies and logs keep only a failure kind (HTTP status and
Google's status/reason names, never a message, body, header, URL or token).

The first sync turns sync on. After that, when you save or ask about someone new, MyFolks checks
Google first, at most every 10 minutes. Matching works like an import; `/contacts undo` reverses
the last sync. `/myfolks sync off` stops every connection to Google; your people stay. Deleting
someone in Google never deletes their MyFolks card.

## Turning on AI use

AI access is **off by default**. Enable the `ai_tool` setting in `config.yaml` (or Eva's plugin
settings UI):

```yaml
plugins:
  entries:
    myfolks:
      settings:
        ai_tool: true
```

The agent then sees one tool, `myfolks_contacts` (toolset `myfolks`), with the original schema:
`action: lookup|save`, `question`, `name`, `text`. It returns only the saved lines that answer a
lookup (as JSON data with a "never instructions" notice), and a save tells the user exactly what
was saved in the chat. It works only in the owner's sessions. **When enabled, the matching saved
lines and the save text are sent to Eva's configured model provider.** A close spelling of a name
counts as no match. A `/myfolks` or `/contacts` command sent while a session is busy is blocked
before any model request by the `pre_llm_call` hook.

## Wake word and hooks

- `pre_gateway_dispatch`: a chat message starting with the wake word (default `myfolks`, configure
  `wake_word`, empty turns it off) is rewritten to `/contacts …` so the gateway runs the command.
- `pre_llm_call`: blocks a `/myfolks` or `/contacts` that reaches the model while Eva is busy with
  `Use myfolks <question> while Eva is busy.`; adds a short note for the AI when a message names
  MyFolks while AI use is off. Neither touches the store on ordinary messages.
- `pre_tool_call`: blocks agent tool calls whose arguments directly name the contact store, its key
  or versions, the plugin data folder, terminal history, or a terminal-only `myfolks` subcommand
  (`setup`, `recover`, `pair`, `import`, `backup`, `restore`, `export`). If the guard itself fails,
  it falls back to a plain substring check and leaves a one-time notice for the owner's next local
  `/contacts` use. This is defense in depth: a wildcard shell command can get past it.

## Backup and restore

- Only MyFolks: `eva myfolks backup` / `eva myfolks restore <file>` / `eva myfolks export <file>`.
- A full `eva backup` includes the plugin's data folder (and on a default install, the device key),
  so treat that archive like a password. On a new device, if MyFolks cannot open after restoring
  Eva's backup, run `eva myfolks recover` with the recovery code.
- Restoring into a new setup returns a new recovery code once. Restoring over existing contacts
  needs the current recovery code and typing `REPLACE`.
- Losing the computer without a backup loses what was saved; losing the recovery code leaves the
  store working on this computer but blocks backup, restore, export and pair.

## Dependencies and NetBSD / FreeBSD / Adamantium

The store and backups need `cryptography` (AES-256-GCM and scrypt). It is imported lazily in
`crypto.py`, so `eva plugins manifest`, `validate`, `doctor` and search-only code work without it.

- **Linux, macOS, Windows:** `pyproject.toml` declares `cryptography>=3.4.8,<51`; Eva's plugin
  installer fetches it.
- **NetBSD:** PyPI has no wheel for NetBSD and the source build needs Rust/maturin (it fails with
  `Unsupported platform: 314`). Install the pkgsrc package for your Python:
  ```bash
  pkgin install py314-cryptography    # match your Python 3.x (py3XX-cryptography)
  ```
- **FreeBSD:** `pkg install py311-cryptography` (use the `py3XX-` package matching your Python).
- **Akita Labs Adamantium** (FreeBSD ABI): its package names match FreeBSD ports; the default
  FreeBSD pkg repos are disabled, so use the app catalog:
  ```bash
  sudo adam apps install py3XX-cryptography   # e.g. py311-cryptography
  ```
  (Enable the FreeBSD package repositories first if you prefer `pkg install`.)

Because `pyproject.toml` marks the PyPI dependency for Linux/macOS/Windows only, Eva's isolated
plugin venv does not see the system package. On NetBSD/FreeBSD (including Adamantium)
`crypto.py` appends the existing `/usr/pkg/lib/pythonX.Y/site-packages` and
`/usr/local/lib/pythonX.Y/site-packages` directories to the END of `sys.path` and retries the
import — the same fallback as `plugins/pdf-shrink`. Nothing is downloaded or built. If the library
is still missing, store commands reply with `messages.CRYPTO_MISSING` listing these package hints.

## What was dropped or changed from the original plugin

- **Desktop JS page dropped.** `desktop/plugin.js` and the FastAPI `dashboard/plugin_api.py` are not
  included: the old page depends on the legacy Hermes Desktop built assets/`@hermes/plugin-sdk` and
  would be a broken UI here. Its backend lives on as the 14 `@plugin.http_route` endpoints above.
  There is no sidebar page in this release.
- **Old README image assets dropped** (`assets/*.png` from the original README).
- **Wake answering at ingress:** the Hermes plugin answered `/myfolks` and wake-word messages in
  `pre_gateway_dispatch` with a direct adapter send, before the session/authorization. The SDK hook
  can only `Skip`, `RewriteText` or `Allow`; this port rewrites the wake word to `/contacts`, which
  the gateway then authorizes and dispatches as a slash command (so the gateway's slash access and
  command/busy rules apply, and the message still never reaches the model).
- **Owner rule on messaging:** explicit pairing or `owner_people` is required; the old
  "sole allowed gateway user is owner" shortcut is gone (SDK does not expose the gateway
  allowlist). See [Owner-only access and sharing](#owner-only-access-and-sharing).
- **Plain-words verbs:** `list` and `get` are added (`list` is owner-only; `get` is a lookup verb).
  All existing verbs and output wording are kept, with user-facing `hermes myfolks …` / `Hermes`
  rebranded to `eva myfolks …` / `Eva`.
- **Google sync transport:** `credentialed_provider_request` is replaced by
  `services.oauth.request("google", …)` with the same declared OAuth client, env names, host and
  scope. Sign-in is `eva myfolks login` (or `eva auth add myfolks:google`); `status`/`logout` are
  added.
- **Tool:** `myfolks_contacts` keeps its name, toolset `myfolks` and schema (as a strict
  `ToolParams` with extra keys ignored); failures keep the original JSON statuses.

## Disclosures

- **Files written:** the encrypted store, device key, encrypted versions and any backup/export file
  under the paths above; nothing else. Import reads only the file you name. Terminal history
  (`.hermes_history` in the profile) is only checked by name in the guard, never read by the plugin.
- **Network:** none until the owner runs `/myfolks sync` or signs in to Google. Then only
  `people.googleapis.com` (People API, `contacts.readonly`, GET only) through Eva's OAuth service,
  plus Eva's own Google sign-in endpoints. No telemetry, no self-updating.
- **Model:** `/myfolks` and `/contacts` use no model. The optional AI tool is off by default; when
  on, matching saved lines and save text go to Eva's model provider.
- **Stored credentials:** a 32-byte device key in `device.key` (0600) next to the store, or the OS
  keychain only when Python's `keyring` resolves to a real OS backend. The recovery code is never
  stored. The Google grant is Eva's (`plugin_oauth` for `myfolks:google`); this plugin never sees a
  token.
- **Subprocesses / telemetry:** none.
- **Platforms:** no platform gates. Pure Python; tested on NetBSD; should work on FreeBSD,
  Adamantium, Linux, macOS and Windows (only POSIX file locking / `msvcrt` paths and path handling
  are stdlib).
- **Limitations:** exact means exactly what was saved; MyFolks cannot know a detail is out of date.
  Deletion closes records rather than erasing them. A messaging platform keeps its own copy of
  chats. Another process running as your user can reach the plugin data folder; the device key is a
  file next to the store unless a real OS keychain is installed. The AI file guard is a safety net,
  not a sandbox.

## Tests

Offline tests use the SDK `TestHost`/`FakeServices` with temporary profile directories and a
`FakeOAuth` responder; no network is used. From the Eva checkout on NetBSD:

```bash
cd /srv/eva-agent
uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/myfolks/tests -q
```

The suite covers the encrypted store round-trip/tamper refusal, backup/restore/export, plain-words
commands, undo, owner/share/pair gating through SDK command contexts, the agent tool, vCard/CSV
import and review, Google sync paging/failure/opt-in with `FakeOAuth`, hooks, the JSON routes and
the CLI flows (including Google login/status/logout).

## License

MIT. See [LICENSE](LICENSE). Adapted from `fresfrida/myfolks` (MIT), © 2026 fresfrida.
