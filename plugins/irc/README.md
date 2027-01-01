# IRC as an Eva platform

Connects [Eva](https://github.com/AkitaLabsInc/eva) to an IRC network (any ircd —
ngIRCd, InspIRCd, UnrealIRCd, ircd-hybrid, Ergo, a bouncer, a public network) as a
first-class platform: Eva gets its own nick, joins channels, answers private messages
and channel mentions, and can send messages from tools, the CLI and cron.

The IRC client ships inside the plugin — **standard library only** (`socket`, `ssl`,
`select`, `threading`, `sqlite3`) — so nothing needs to be installed in Eva's Python
environment and nothing is lost when an update replaces the venv. It runs the same on
NetBSD, FreeBSD, Linux, macOS and Windows, and on Adamantium (FreeBSD ABI). There are no
platform gates and no compiled dependencies.

- **Inbound** — PRIVMSGs and CTCP ACTIONs from allowlisted nicks become Eva turns.
  In channels Eva only hears messages that mention its nick (`eva: hi`, `eva, hi`,
  `eva hi`, or the nick anywhere in the line) unless `mention_required` is switched off;
  private messages always reach the agent. IRC formatting (bold/italic/underline/colour
  codes) is stripped, `\x01ACTION …\x01` becomes plain text, and every message is logged
  to a local ring buffer.
- **Outbound** — replies go back to the channel or nick, split into as many PRIVMSGs as
  needed so every relayed line stays within the 512-byte IRC limit (including CRLF and
  the server's `:nick!user@host` prefix).
- **Connection** — plain TCP (6667) or TLS (6697), optional server password (`PASS`) and
  SASL PLAIN, NICK/USER registration with `eva_`/`eva__` fallback on 433, keepalive
  PING/PONG, automatic reconnect with exponential backoff, and re-JOIN of configured
  channels after a drop.
- **Tools and CLI** — the `irc` toolset (`irc_status`, `irc_channels`, `irc_send`,
  `irc_history`, `irc_join`, `irc_part`) and `eva irc status|channels|send|history`.

## At a glance

| | |
|---|---|
| Plugin name | `irc` |
| Registered platform | `irc` — the key under `platforms:` |
| Kind | `platform` — one gateway adapter plus the `irc` toolset and CLI |
| Eva | 1.1.0 or newer (`requires_hermes` floor) |
| Dependencies | none — standard library only |
| Transport | TCP, or TLS 1.2+ with certificate + hostname verification (optional private CA) |
| Auth | optional server password (`PASS`), optional SASL PLAIN |
| Local data | `<services.data_dir>/irc_state.sqlite3` (ring buffer, channels, status) |
| Platforms | NetBSD, FreeBSD, Linux, macOS, Windows; Adamantium (FreeBSD ABI) |
| Licence | MIT — © Akita Labs |

## Install

From the Eva Market catalog (once listed):

```bash
eva plugins install irc --enable
```

Or from the monorepo checkout:

```bash
eva plugins install file:///path/to/eva-market --ref <40-char-sha> --enable
```

A manual copy into `$HERMES_HOME/plugins/irc` followed by `eva plugins enable irc`
works too. You also need a reachable IRC server (or run a private ircd, below).

### Running an ircd for testing

**NetBSD** — ngIRCd is in pkgsrc and is the lightest option:

```bash
pkgin install ngircd
# InspIRCd is NOT packaged in pkgsrc (pkgin search inspircd finds nothing);
# build it from upstream source if you need it. Also available: ircd-hybrid,
# unrealircd and miniircd.
```

A minimal ngIRCd config for a loopback test server (`/usr/pkg/etc/ngircd.conf` or a
throwaway file):

```ini
[Global]
    Name = eva-test.local
    Info = Eva test ircd
    Listen = 127.0.0.1
    Ports = 6667

[Options]
    PidFile = /var/ngircd/ngircd.pid
```

Start it in the foreground with `ngircd -f /usr/pkg/etc/ngircd.conf -n` (or copy the
pkgsrc rc.d example `/usr/pkg/share/examples/rc.d/ngircd` into `/etc/rc.d` and run
`service ngircd start`).

**FreeBSD** — `pkg install ngircd`, config `/usr/local/etc/ngircd.conf`,
`service ngircd start`.

**Linux (Debian/Ubuntu)** — `apt install ngircd`, config
`/etc/ngircd/ngircd.conf`, `systemctl start ngircd` (Fedora/RHEL:
`dnf install ngircd`).

**Adamantium** — FreeBSD-based (`sys.platform` is `freebsdXX`), so the FreeBSD paths
apply: `ngircd` lives under `/usr/local` (config `/usr/local/etc/ngircd.conf`). Note
that Adamantium ships a signed app catalog and leaves the general FreeBSD `pkg`
repositories disabled by default: install from its catalog if it carries ngIRCd
(`sudo adam apps install ngircd`), otherwise enable the FreeBSD package repositories
and use `pkg install ngircd`; `service ngircd start` once installed.

For a public network use its TLS port (typically 6697) and SASL. For a quick local test
without installing anything, the plugin's own test suite runs a fake ircd in Python.

## Configuration

Settings live in the plugin's own settings (`plugins.entries.irc.settings`, described
by `config_schema` in `plugin.yaml`); secrets live in the profile `.env` via
`optional_env`. Settings can be edited in the dashboard or with `eva config set`:

```bash
eva config set --force plugins.entries.irc.settings.server "irc.example.org"
eva config set --force plugins.entries.irc.settings.port 6697
eva config set --force plugins.entries.irc.settings.tls true
eva config set --force plugins.entries.irc.settings.nick "eva"
eva config set --force plugins.entries.irc.settings.channels '["#eva", "#ops"]'
eva config set --force plugins.entries.irc.settings.default_channel "#eva"
```

Resolution order for each key: `platforms.irc.extra` (including environment values
seeded by the platform) → plugin settings → declared environment variables →
default.

Environment variables (all declared in `plugin.yaml`):

```bash
EVA_IRC_SERVER=irc.example.org        # server hostname (optional if set in settings)
EVA_IRC_PORT=6697                     # default: 6667 plain, 6697 with tls
EVA_IRC_TLS=true                      # connect over TLS (default false)
EVA_IRC_NICK=eva                      # nick to register (default eva)
EVA_IRC_CHANNELS="#eva,#ops"          # channels to join after registration
EVA_IRC_DEFAULT_CHANNEL=#eva          # proactive-send / history default channel
EVA_IRC_SASL_USERNAME=account         # enables SASL PLAIN with the password below
EVA_IRC_SASL_PASSWORD=***             # secret: profile .env
EVA_IRC_SERVER_PASSWORD=***           # secret: PASS server password (optional)
EVA_IRC_ALLOWED_USERS=alice,bob       # REQUIRED for inbound turns (see below)
EVA_IRC_HOME_CHANNEL=#eva             # home channel for cron deliver=irc
```

The platform also accepts `platforms.irc.token` as the server password (same slot the
gateway uses for a platform token) and `platforms.irc.extra` keys with the same names
as the settings. Two secrets have no setting: the server password
(`EVA_IRC_SERVER_PASSWORD`) and the SASL password (`EVA_IRC_SASL_PASSWORD`).

### Settings reference

| Setting | Default | Meaning |
|---|---|---|
| `server` | `""` | IRC server hostname |
| `port` | `0` | TCP port; `0` = 6667 plain, 6697 with TLS |
| `tls` | `false` | Connect over TLS |
| `use_tls_verify` | `true` | Verify certificate + hostname; `false` disables verification (unsafe) |
| `tls_ca_file` | `""` | PEM CA bundle for a private CA / self-signed certificate |
| `nick` | `eva` | Nickname; on 433 (in use) tries `eva_`, `eva__`, `eva___`, `eva_4` |
| `username` | `eva` | Ident / USER name |
| `realname` | `Eva` | Real name field |
| `channels` | `[]` | Channels to JOIN after registration (list or comma-separated) |
| `default_channel` | `""` | Channel for proactive sends and the `irc_history` default |
| `sasl_username` | `""` | SASL PLAIN account (password in `EVA_IRC_SASL_PASSWORD`) |
| `mention_required` | `true` | Channels: only messages mentioning the bot's nick start a turn |
| `reconnect_seconds` | `2.0` | Base reconnect delay; doubles up to `reconnect_max_seconds` |
| `reconnect_max_seconds` | `60.0` | Maximum reconnect delay |
| `message_limit` | `400` | Max bytes of text per IRC line (0 = automatic from the 512-byte budget) |
| `history_limit` | `200` | Messages kept per channel in the local ring buffer |
| `ping_interval` | `120.0` | Seconds between client keepalive PINGs (0 disables) |
| `connect_timeout` | `15.0` | Seconds for connect + registration |
| `dedupe_seconds` | `1.0` | Identical (chat, nick, text) inside this window counts once (0 disables) |

### Allowlist, mentions and the home channel

Eva's plugin SDK has no `trusted_inbound` flag, so the trust boundary is the nick
allowlist in **`EVA_IRC_ALLOWED_USERS`**: a comma-separated list of IRC nicks. While it
is empty **every inbound sender is refused** (the gateway's own allowlist behaves the
same way). The adapter matches case-insensitively by RFC 1459 nick casemapping; `*`
explicitly allows everyone. (The gateway's own allowlist pass is case-sensitive, so
write each nick with the exact case you use on IRC.) `allowlist_suppresses_pairing`
keeps unknown senders from pairing.

- **Channels** (`#chan`, `&chan`, `+chan`, `!chan`): a message reaches the agent only
  from an allowlisted nick **and**, with `mention_required: true` (default), only when it
  mentions Eva's nick (`eva: hello` strips the address; `hey eva` keeps the text).
  Everything else in a joined channel is still written to the local history log and
  counted as `dropped_unmentioned` / `dropped_allowlist`.
- **Private messages** (target is Eva's nick): no mention needed, allowlist still
  applies. Chat id is the sender's nick.
- **Home channel**: `EVA_IRC_HOME_CHANNEL` (e.g. `#eva`) is what the gateway uses for
  proactive messages and cron `deliver=irc`; `standalone_send` falls back to it (then to
  `default_channel`) when the target is blank. `irc_history` with no channel uses it too.

### Tools (toolset `irc`)

| Tool | Arguments | Returns |
|---|---|---|
| `irc_status` | none | `connected`, `configured`, `nick`, `server`, `port`, `tls`, `joined_channels`, `configured_channels`, `default_channel`, `home_channel`, `allowlist {nicks, enabled}`, `mention_required`, `counts {seen, dispatched, sent, dropped_*, notices, reconnects, errors}`, `connected_since`, `last_error`, `database` |
| `irc_channels` | none | `count`, `channels [{name, topic, joined, configured, members, member_count, updated_at}]` |
| `irc_send` | `target` (channel or nick), `message`, `action` (bool, CTCP ACTION) | `{sent: true, target, parts, message_ids}` or a ToolError (`reason`: `target_required`, `message_required`, `bad_target`, `send_failed`) |
| `irc_history` | `channel` (optional; default home/default channel, else all), `limit` (default 20, clamped 1–200) | `channel`, `count`, `messages [{ts, channel, nick, kind, text}]` (`kind`: message, action, notice, join, part, kick, topic) |
| `irc_join` | `channel` | `{sent: true, channel, joined}` — needs the running gateway's IRC connection |
| `irc_part` | `channel`, `reason` (optional) | `{sent: true, channel, joined}` — needs the running gateway's IRC connection |

`irc_send` uses the gateway's live IRC connection when it runs in the gateway process
(the default `plugins.isolation: in_process`); otherwise it opens a short-lived
connection, sends, and quits. `irc_join`/`irc_part` always need the live connection and
return a ToolError with `reason: not_connected` when called from a separate process.

### CLI

```bash
eva irc status                 # connection state, channels, allowlist, counters (--json)
eva irc channels               # joined/configured channels with topics and members (--json)
eva irc send '#general' 'hello from the shell'
eva irc send '#general' 'waves' --action      # CTCP ACTION (/me)
eva irc history                # recent ring-buffer log for the home/default channel
eva irc history '#general' --limit 50         # or a specific channel (--json)
```

`eva irc send` connects with the resolved settings/secrets, sends (splitting long text),
quits, and appends to the local history.

### Cron and other out-of-process sends

The platform's `standalone_send` lets cron jobs with `deliver=irc` (and any other
out-of-process sender) deliver a message: it opens a short-lived connection, registers
(including PASS/SASL as configured), sends to the target chat id — or the home channel /
`default_channel` when none is given — and quits. Set `EVA_IRC_HOME_CHANNEL=#eva` so
scheduled messages know where to go.

## Local data and disclosure

- **One outbound IRC connection per gateway** to the configured `server:port`, over TCP
  or TLS (TLS 1.2+; system trust store, or `tls_ca_file`; verification on unless
  `use_tls_verify` is explicitly turned off, which logs a warning). The plugin also opens
  a **short-lived connection** for cron/standalone sends, `eva irc send`, and `irc_send`
  when the gateway connection is not in the same process.
- **No subprocesses, no telemetry, no other network targets.** The only network
  destinations are the IRC server(s) you configure. DNS resolution of `server` is the
  system resolver's.
- **Secrets**: the server password is read from `platforms.irc.token` or
  `EVA_IRC_SERVER_PASSWORD`; the SASL password from `EVA_IRC_SASL_PASSWORD`. They are
  sent only to the configured IRC server (PASS / SASL PLAIN — use TLS for SASL PLAIN on
  an untrusted network). `server` and `sasl_username` may be seeded into
  `platforms.irc.extra`; passwords never are.
- **Files written**: `<services.data_dir>/irc_state.sqlite3` (for example
  `$HERMES_HOME/plugin-data/irc/irc_state.sqlite3`). It holds the per-channel message
  ring buffer (`history_limit`, default 200 entries per channel, 4096 characters each),
  channel topics/members/joined flags, counters, the last error, and the last registered
  nick/server. Nothing is written outside the plugin data directory. The ring buffer is
  a convenience log, not durable state: SQLite runs without a per-message fsync, so a
  power loss can lose the newest entries. Deleting the file resets history and status;
  if the file is ever corrupt it is moved aside to `irc_state.sqlite3.corrupt-<ts>` and
  a fresh one is created on the next open.
- **Inbound content is data**: messages are passed to the agent as chat text. Anyone on
  a joined channel can write to its history; only allowlisted nicks can start turns, and
  in channels only when they mention the bot — and for allowlisted users Eva's normal
  gateway commands (such as `/new`) work as they do on any chat platform. Choose your
  channels and allowlist with that in mind.
- **Attachments/media**: IRC is text-only in this plugin. Outbound messages with media
  are refused (`IRC replies carry text only`); inbound files are not downloaded.
- **No editing or deleting** of sent messages (IRC has no edit/delete).

## Notes and limitations

- CTCP requests other than `ACTION` (`VERSION`, `PING`, `TIME`, …) are ignored; the
  plugin does not answer them.
- Long outbound text is split on word boundaries (or on a UTF-8 character boundary when
  a single word is too long) so every PRIVMSG stays inside the RFC 2812 512-byte line
  limit; a very long reply becomes several messages (each reported in the Receipt's
  `delivered_ids`). One send produces at most 64 PRIVMSGs; past that the last message is
  replaced with `[truncated: message too long for IRC]`.
- `NOTICE` messages are logged (kind `notice`) but never start an agent turn — this
  keeps NickServ/ChanServ chatter and server notices from burning turns.
- Incoming messages with identical chat, nick, kind and text within `dedupe_seconds`
  (default 1s) count once: this absorbs duplicates a bouncer or reconnect replay can
  produce. Set `dedupe_seconds: 0` to disable.
- Channel membership (`irc_channels` `members`) is filled from the server's 353/366
  names reply on join and then maintained from JOIN/PART/KICK/NICK/QUIT events.
- The gateway owns the single connection: chat replies, `irc_send` (in-process) and
  `irc_join`/`irc_part` all use it. Other processes use short-lived connections.

## Test

Offline (a fake ircd over loopback sockets; no network, no external server). From the
Eva checkout so `hermes_sdk` imports:

```bash
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python "$(ls /srv/eva-home/installs/*/environments/*/venv/bin/python3.14 | head -1)" \
  python -m pytest /srv/eva-market/plugins/irc/tests -q
```

Validation:

```bash
eva plugins validate /srv/eva-market/plugins/irc --require-sdk
eva plugins manifest /srv/eva-market/plugins/irc --check
eva plugins doctor /srv/eva-market/plugins/irc
```

## Platform notes

- Pure Python 3.11+ standard library; no wheels, no compiled extensions, no OS gates.
  Verified on NetBSD 11.1; the same code paths apply on FreeBSD, Linux, macOS, Windows
  and Adamantium (FreeBSD ABI).
- TLS uses the system trust store (`ssl.create_default_context()`); on NetBSD that is
  the `openssl`/`ca-certificates` (or `mozilla-rootcerts`) store installed with pkgsrc.

## Licence

MIT — © Akita Labs. See `LICENSE`.
