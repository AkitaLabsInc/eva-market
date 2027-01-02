# pass-secrets

A first-party Eva plugin that bridges a local [`pass`](https://www.passwordstore.org/)
(password-store) installation into Eva in both directions:

- **Reading:** at startup, entries from your GPG-encrypted, git-backed store are
  resolved into environment variables through Eva's secret-source system.
- **Writing:** the `/secret` slash command stores a new entry from chat,
  with the value passed to `pass` over stdin and never shown back.

Built on the Eva SDK (`hermes_sdk.Plugin`, `requires_hermes >=1.1.0`). Runs on
NetBSD, FreeBSD, Linux and macOS. There is no network path anywhere in this
plugin: the only external programs it runs are the local `pass`, `bash` and
`gpg` from your `PATH`.

## Requirements

| Need | Notes |
| --- | --- |
| `pass`, `bash`, `gnupg` | `pass` is a bash script, so the plugin checks for both binaries and fails cleanly (see below) when either is absent |
| An initialised store | `pass init <GPG_KEY_ID>` before first use |
| `git` | Only if your own store uses pass's git integration |

Install hints the plugin itself prints, per platform:

| Platform | Command |
| --- | --- |
| NetBSD | `pkgin install pass gnupg bash` |
| FreeBSD | `pkg install password-store gnupg bash` |
| macOS | `brew install pass gnupg bash` |
| Debian / Ubuntu | `sudo apt install pass gnupg bash` |
| Fedora | `sudo dnf install pass gnupg bash` |
| Arch | `sudo pacman -S pass gnupg bash` |

No Python packages beyond the standard library are required.

## Configuration

Reading and writing are configured in two different places, because the SDK
plugin cannot read Eva's `secrets:` section back. Keep the two store paths
pointed at the same directory.

### Read side — `secrets.pass` in the profile's `config.yaml`

```yaml
secrets:
  sources: [pass]              # ordering matters if you run several sources
  pass:
    enabled: true
    store_path: ~/.password-store
    subdirs: [shared, work]    # folders to scan (default: [shared])
    override_existing: true    # fetched values replace .env/shell ones (default)
    timeout_seconds: 30        # overall budget for one fetch
```

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Master switch for the source |
| `store_path` | `~/.password-store` | Password-store directory to walk |
| `subdirs` | `[shared]` | Store folders to scan; a single string is accepted too |
| `override_existing` | `true` | Let pass values win over `.env`/shell values |
| `timeout_seconds` | `30` | Wall-clock budget Eva allows the whole fetch |

### Write side — plugin setting for `/secret`

```yaml
plugins:
  entries:
    pass-secrets:
      settings:
        store_path: ~/.password-store
```

or `eva config set --force plugins.entries.pass-secrets.settings.store_path "~/.password-store"`.

Where `/secret` writes, in order: the plugin setting above (also remembered in
plugin state, so it survives remove/reinstall), the remembered state value,
`PASSWORD_STORE_DIR`, then `~/.password-store`. If you customise
`secrets.pass.store_path`, mirror it here (or via `PASSWORD_STORE_DIR`) so
writes land where reads come from.

## Reading: how a fetch works

The plugin registers one bulk `SecretSource` named `pass`
(`plugin.provider(...)`). Eva's orchestrator calls `fetch(cfg, home_path)` at
startup when `secrets.pass.enabled` is set; the plugin only fetches — Eva
applies precedence, conflict detection, protected-variable rules and
provenance, and writes the process environment. The plugin itself never sets
an env var, never prompts, and never raises out of `fetch`.

1. The store folders in `subdirs` are walked for `*.gpg` files, in sorted
   path order. A subdir that would escape the store (`..` segments) is
   skipped with a warning; a missing one is a warning too.
2. Each entry is decrypted with `pass show -- <path>` — an argv list, never a
   shell — with a 10-second per-entry timeout, stdin attached to `/dev/null`
   (so a prompting helper fails fast), and a trimmed child environment:
   `PATH`, `HOME`, locale variables, proxy/TLS settings and the gpg-agent
   variables (`GNUPGHOME`, `GPG_AGENT_INFO`, `GPG_TTY`,
   `DBUS_SESSION_BUS_ADDRESS`). `PASSWORD_STORE_DIR` is pinned to the
   configured store, and profile credentials are not forwarded.
3. The entry's leaf filename becomes the env-var name. Leaves that are not
   valid env-var names are skipped with a warning; when two entries claim the
   same name, the first in sorted order wins and the rest are warned about.
4. One bad entry (failed decrypt, empty value, timeout) never sinks the
   fetch: it becomes a warning and the remaining entries still load.
5. The resulting `{ENV_VAR: value}` map is returned to Eva.

Degraded setups report through the result's error kind instead of crashing:

- `pass` missing from `PATH`, or `bash` missing (pass needs it) →
  `BINARY_MISSING`, with the platform install command in the message.
- Store directory missing → `NOT_CONFIGURED`, pointing at `pass init`.
- Malformed config values fall back to defaults rather than raising.

### Audit log

Each fetch attempt appends one line to `audit.log` in the plugin data
directory (`<profile home>/plugin-data/pass-secrets/audit.log`):

```
2026-12-31T19:55:00+0000 profile=default event=resolved entries=3 warnings=1 ms=42 names=API_KEY,DB_PASSWORD,WORK_TOKEN
```

Fields: timestamp, profile, event (`resolved`, `binary_missing`,
`store_missing`, `internal_error`), counts, duration, truncated error text
and the env-var **names** (sorted). Values are never logged. Writing the line
is best-effort; a failure there never breaks a fetch.

### Prompt note and reply scrubbing

- The plugin registers a conditional system-prompt section
  (`pass-secrets-resolution`, max 1600 chars) telling the model that secrets
  come from the pass store, that names in `terminal.env_passthrough` are
  injected into child processes automatically (so it should not shell out to
  `pass show`), and that provider credentials are runtime-only. The section
  appears only for a profile whose source ran in this process. In unattended
  sessions (`HERMES_CRON_SESSION` / `HERMES_SINGLE_QUERY_SESSION` set) it adds
  a fail-closed paragraph: report a missing secret, never improvise one.
- Fetched values of 8+ characters are remembered in memory only and scrubbed
  from model replies by a held-stream `transform_llm_output` hook, replaced
  with `[REDACTED:<NAME>]`; Eva's own redactor is applied afterwards when
  available. Shorter values are not scrubbed by this plugin (false-positive
  risk), and tool outputs / child stdout are covered by Eva core's own
  scrubbing of applied secret-source values, not by this hook.

## Writing: the `/secret` command

```
/secret shared/MY_API_KEY <value>       # every profile reads shared/
 /secret agentname/MY_API_KEY <value>     # only that agent's folder
```

Rules and behaviour:

- The name must be a store path with at least one directory segment.
  Segment characters are letters, digits, `.`, `_`, `-`; `..`, a leading
  `/`, a leading dot, and the reserved `breakglass` prefix are refused.
  A bare word is rejected, so a mistyped command cannot store an entry
  named after a verb.
- The value is everything after the first space, taken verbatim (outer
  whitespace trimmed, NUL bytes refused). It is written with
  `pass insert -m -f <name>` on **stdin** — never in argv — under a
  20-second timeout, with the same allowlisted child environment and the
  store pinned as above.
- Success replies name the entry only (`stored \`shared/MY_API_KEY\``).
  If the leaf is not `UPPER_SNAKE_CASE` the entry is still stored, but the
  reply warns it will not be injected as an env var.
- Failures reply `failed to store <name> — <scrubbed diagnostic>`: the
  literal value is replaced with `[REDACTED]` first, then Eva's redactor
  runs when available. The value is never echoed back, logged, or added
  to the conversation — Eva consumes plugin slash commands before any
  agent turn, so it is not sent to the model either.

### Why there is no `!secret` ingress lane

Earlier versions stored secrets through a legacy pre-auth ingress hook
(`!secret <name> <value>`), replying before sender authorisation and before
any session existed. The SDK plugin model has no equivalent of that hook —
its gateway dispatch target can only skip/rewrite/allow and has no reply
channel — so the lane was dropped in favour of `/secret`:

- Authorisation and slash-command access are Eva's (gateway auth and slash
  policy); the retired `chat_allowed_users` setting no longer exists.
- With the plugin disabled, `/secret` is simply an unknown command; it is
  never forwarded to the model as free text.
- Do not resurrect `!secret`: in the CLI a leading `!` means shell mode,
  and in chat it would be ordinary model-bound text.
- Caveats that remain: the command line is typed into a chat/terminal
  surface and may be kept in that client's input history; Eva's
  `pre_command` observer hook sees the raw arguments of recognised slash
  commands; and the value passes through the surface process's memory.

## Disclosures

- **Subprocesses:** runs the local `pass`/`bash`/`gpg` binaries (and `git`
  only if your store invokes it) as argv lists, never through a shell.
  Both reads and writes pin `PASSWORD_STORE_DIR` to the configured store.
- **Store access:** walks `store_path` for `*.gpg` files and decrypts each
  configured entry. If your key needs a passphrase, `gpg-agent` handles it;
  the plugin never prompts.
- **Bulk injection:** everything under the configured `subdirs` becomes
  process env vars. Configure the subdirs narrowly.
- **Overrides:** `override_existing` defaults to true, so pass values
  replace `.env`/shell values unless `secrets.preserve_existing` names the
  variable or you set it false. The plugin declares no protected env vars
  (pass auth is via gpg-agent, not an env bootstrap token).
- **Files written:** one `audit.log` line per fetch (names only) in the
  plugin data directory; `/secret` writes one store entry per invocation,
  with no confirmation prompt and no undo.
- **No network, no telemetry, no background work.**

## Tests

Offline — a fake `pass` executable serves a throwaway fixture store; no real
store, GPG or network is touched:

```bash
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/pass-secrets/tests -q
```

## Changelog

- **1.4.1** — clean-room rewrite of the plugin internals: fresh modules
  (`passcli` for subprocess handling, `vault` for the secret source,
  `slash` for `/secret`) implementing the same public contract — plugin
  name, `secrets.pass` config keys, env-var injection, `/secret` command,
  audit log format and prompt section. Tests ported to the new internals.
- **1.4.0** — Eva SDK port: secret source via `plugin.provider`, prompt
  note via `system_prompt_section`, reply scrubbing via a held-stream
  output hook, storing via the `/secret` slash command (the legacy
  `pre_gateway_dispatch` ingress hook and `!secret` were removed;
  `chat_allowed_users` retired).

## License

MIT — see [LICENSE](LICENSE). © 2026 Akita Labs.
