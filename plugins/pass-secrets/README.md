# pass-secrets

**pass (password-store) secret source and `/secret` command for [Eva](https://github.com/AkitaLabsInc/eva).** Resolves secrets from a local GPG-encrypted, git-tracked password store into environment variables at startup, and stores new secrets from the `/secret` slash command.

Adapted from [`dyiapanis/pass-secrets`](https://github.com/dyiapanis/pass-secrets) (MIT), © D Yiapanis. This first-party version is ported to the Eva SDK (`hermes_sdk.Plugin`, `requires_hermes >=1.1.0`) and runs on NetBSD, FreeBSD, Linux and macOS.

## Why

If your secrets already live in [`pass`](https://www.passwordstore.org/) — GPG-encrypted, git-backed, fully offline — this lets Eva read them as a first-class secret source instead of migrating to a hosted vault. There is no network dependency and no token expiry.

## Requirements

- `pass` (a bash script), `bash` and `gnupg` on `PATH`. `git` is only needed if your own pass store uses pass's git integration.
- An initialized store: `pass init <GPG_KEY_ID>`.
- No Python dependencies beyond the standard library.

Per-platform install (the plugin checks both `pass` and `bash` on `PATH`):

| Platform | Command |
| --- | --- |
| NetBSD | `pkgin install pass gnupg bash` |
| FreeBSD | `pkg install password-store gnupg bash` |
| macOS | `brew install pass gnupg bash` |
| Debian / Ubuntu | `sudo apt install pass gnupg bash` |
| Fedora | `sudo dnf install pass gnupg bash` |
| Arch | `sudo pacman -S pass gnupg bash` |

## Configuration

The **read half** is an Eva secret source configured under `secrets.pass` in the profile's `config.yaml`:

```yaml
secrets:
  sources: [pass]              # order matters when other sources are enabled
  pass:
    enabled: true
    store_path: ~/.password-store
    subdirs: [shared, work]    # pass directories to walk (default: [shared])
    override_existing: true    # pass wins over .env/shell (this is the default)
    timeout_seconds: 30        # wall-clock budget for fetch()
```

The **write half** (`/secret`) uses its own plugin setting for the store directory:

```yaml
plugins:
  entries:
    pass-secrets:
      settings:
        store_path: ~/.password-store   # keep equal to secrets.pass.store_path
```

or `eva config set --force plugins.entries.pass-secrets.settings.store_path "~/.password-store"`.

> **Store path caveat:** the SDK plugin cannot read the `secrets.pass` config section, so `/secret` resolves its target as plugin setting `store_path` → the value remembered in plugin state → `PASSWORD_STORE_DIR` → `~/.password-store`. If you customize `secrets.pass.store_path`, set the plugin setting (or `PASSWORD_STORE_DIR`) to the same directory so writes land where `fetch()` reads.

## Read half — the secret source

The plugin registers a `SecretSource` (`pass`) with Eva's secret-source orchestrator at plugin activation. **You fetch; the orchestrator applies** — the plugin never writes the process environment itself, never prompts, never raises. Each pass entry's leaf filename becomes the env-var name.

1. Eva calls `fetch(cfg, home_path)` at startup when `secrets.pass.enabled` is true.
2. `fetch()` walks each configured subdirectory of `store_path` for `*.gpg` files, sorted by path.
3. For each entry it runs `pass show -- <path>` as an argv list (no shell), with a **10-second timeout per entry**, a minimal allowlisted environment (`PATH`, `HOME`, locale, proxy/TLS variables, the GPG agent variables `GNUPGHOME` / `GPG_AGENT_INFO` / `GPG_TTY` / `DBUS_SESSION_BUS_ADDRESS`) and `PASSWORD_STORE_DIR` pinned to the configured store. `stdin` is `/dev/null` so a prompting helper fails fast instead of hanging.
4. Leaf names that are not valid env-var names are skipped with a warning; the first entry claiming a name wins, and duplicates are warned about. An individual entry failure (non-zero exit, empty value, timeout) is a warning — the remaining entries still load.
5. The merged `{ENV_VAR: value}` returns to Eva's orchestrator, which handles precedence, conflict detection, protected variables and provenance.

Missing or broken setups fail cleanly:

- `pass` or `bash` not on `PATH` → `BINARY_MISSING` with the platform install hint.
- Store directory missing → `NOT_CONFIGURED` with the `pass init` hint.
- Individual entry fails → warning collected, the rest still load.

## Write half — `/secret`

The same plugin stores a new entry from any Eva surface that supports plugin slash commands:

```
/secret <name> <value>
```

Examples:

```
/secret shared/MY_API_KEY sk-abc123      # every agent/profile
/secret agentname/MY_API_KEY sk-abc123   # one profile's directory only
```

- `<name>` is a pass path with at least one directory segment: `shared/KEY` or `<agent>/KEY`. Segment characters are letters, digits, `.`, `_` and `-`; `..`, a leading `/`, a leading dot and the reserved `breakglass` prefix are refused. A bare word is rejected so a mistyped command cannot store an entry named `get`.
- The value is everything after the first space, stored verbatim (outer whitespace trimmed). It is piped to `pass insert -m -f <name>` on **stdin** — never on argv — with a 20-second timeout, the same allowlisted child environment and `PASSWORD_STORE_DIR` pointing at the store above.
- A leaf that is not `UPPER_SNAKE_CASE` is still stored, but the reply warns that it will not be injected as an env var.
- **The value is never echoed back.** Replies name the entry only. On failure the reply carries a short scrubbed diagnostic: the literal value is replaced first, then `services.redaction.redact` is applied when available.

### What replaced the `pre_gateway_dispatch` ingress hook

Version 1.3 intercepted `!secret <name> <value>` at ingress through the legacy `pre_gateway_dispatch` hook, before sender authorization and before any session existed, and replied through the gateway adapter. The SDK plugin model has no drop-in equivalent of that pre-auth hook: its `gateway.before_dispatch` target answers only `Skip` / `RewriteText` / `Allow` from an `Inbound` snapshot and has no reply channel, so the ingress lane was **dropped**. The store lane is now the `/secret` slash command:

- Eva handles a plugin slash command **before** any agent turn. The handler consumes the raw arguments when the command runs; the value is not added to the conversation and is not sent to the model. The handler's return value is the only reply.
- If the plugin is disabled, `/secret` is an unknown command: the gateway replies with an unknown-command notice and the CLI says nothing was sent; in neither case is it forwarded to the model as free text.
- Sender authorization and slash-command access are now **Eva's** (gateway auth and slash access policy). The old `chat_allowed_users` setting is retired.
- `!secret` is **gone**. Do not use it: in the interactive CLI a leading `!` enters shell mode, and in chat a leading `!` message is ordinary text that would be sent to the model.
- Remaining caveats: the command line is still typed into the chat surface, so a chat client or terminal may keep it in input history; Eva's `pre_command` observer hook receives the raw arguments (`args_raw`, including the value) for recognized slash commands, so treat installed plugins as trusted; and the entry value passes through the surface process memory before it is written.

## What you'll see in session prompts

The plugin registers a conditional system-prompt section (`pass-secrets-resolution`) explaining that secrets resolve from the pass store, that `terminal.env_passthrough` names are injected into child processes, and that provider credentials are runtime-only. It appears only for a profile where `fetch()` ran in this process (i.e. `secrets.pass.enabled` was true). In scheduled or single-query sessions (`HERMES_CRON_SESSION` / `HERMES_SINGLE_QUERY_SESSION` present in the process environment) the note adds a fail-closed paragraph: a missing secret must be reported, never improvised around. That unattended detection is best-effort from the process environment.

## Redaction

Every fetched value at least 8 characters long is kept in memory (never logged or persisted) and scrubbed from model replies by a held-stream `transform_llm_output` hook, replaced with `[REDACTED:<NAME>]`; the hook also applies `services.redaction.redact` when available. This is defence in depth: Eva core separately registers applied secret-source values for its own exact-value scrubbing of replies and tool results. Short values are skipped by the plugin's hook (false-positive risk); tool outputs and child-process stdout are not scrubbed by this plugin.

## Audit log

Every fetch attempt appends one line to the plugin's data directory — `services.data_dir`, i.e. `<profile home>/plugin-data/pass-secrets/audit.log`:

```
2026-12-31T19:55:00+0000 profile=default event=resolved entries=3 warnings=1 ms=42 names=API_KEY,DB_PASSWORD,WORK_TOKEN
```

Fields: timestamp, profile, event (`resolved`, `binary_missing`, `store_missing`, `internal_error`), entry count, warning count, duration, truncated error text, and the env-var **names only** — sorted. Values are never written to the log. Audit logging is best-effort; a logging failure never breaks a fetch.

## Disclosures

- **Shells out to the local `pass`, `bash` and `gpg` binaries** (and `git` only if your pass store itself invokes it) as argv lists, never through a shell. `PASSWORD_STORE_DIR` pins both reads and writes to the configured store.
- **Reads your GPG-encrypted store** by walking `store_path` for `*.gpg` files and running `pass show -- <path>` per entry. If your key needs a passphrase, `gpg-agent` handles it; the plugin never prompts.
- **Bulk injection:** everything under the configured `subdirs` becomes env vars. Configure narrowly — don't point it at a store subdirectory containing material you wouldn't put in a process environment.
- **Injects env vars over `.env`:** `override_existing` defaults to `true`, so a value in pass replaces a stale `.env`/shell value unless `secrets.preserve_existing` names it or you set `override_existing: false`.
- **Audit log holds env-var names only**, never values, in the plugin data directory (see above).
- **`/secret` writes one entry per invocation** with `pass insert -m -f`, directly into the configured store; there is no confirmation or undo. Values are not logged or echoed back.
- **No network, no telemetry, no background work.** Subprocesses, filesystem reads/writes and the prompt note only.
- **No protected env vars:** pass uses the GPG agent, not an env-var bootstrap token.

## Behaviour changes from 1.3.0

- Ported to the Eva SDK (`hermes_sdk.Plugin`): the secret source is registered via `plugin.provider(<SecretSource factory>)`, the prompt note via `plugin.system_prompt_section`, reply redaction via `@plugin.on(model.output, hold_stream=True)`, and the store lane via `@plugin.command("secret", ...)`.
- The legacy `pre_gateway_dispatch` ingress hook and `!secret` are removed; `/secret` is the only store lane (see above). `chat_allowed_users` is retired — Eva's own auth/slash-access rules apply.
- The plugin now checks for `bash` on `PATH` (pass is a bash script), and the install hints cover NetBSD (`pkgin install pass gnupg bash`) and FreeBSD (`pkg install password-store gnupg bash`).
- `secrets.pass.store_path` is now passed to `pass show` via `PASSWORD_STORE_DIR`, so a custom store path is actually read by `pass` as well as walked by the plugin.
- `/secret` uses its own `store_path` plugin setting / state / `PASSWORD_STORE_DIR` fallback (see the caveat above); plugin platform gates no longer exclude BSD.

## License

MIT — see [LICENSE](LICENSE). Original work © 2026 D Yiapanis; adapted from [`dyiapanis/pass-secrets`](https://github.com/dyiapanis/pass-secrets) (MIT).
