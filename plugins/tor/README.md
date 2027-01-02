# Tor

Status, configuration and service control for the **system Tor client**, from chat or the shell.

The plugin never runs its own Tor daemon. `eva tor apply` renders your settings into a managed
fragment — `eva-tor.conf` beside the main torrc, included with `%include` — verifies it with
`tor --verify-config`, and only restarts Tor when you ask. Start/stop drive the installed
service (`/etc/rc.d/tor onestart|onestop` on NetBSD, `service tor` on FreeBSD, systemd on
Linux), and bootstrap progress is read from the cookie-authenticated control port.

Pairs with Eva's built-in browser Tor (`browser.use_tor`): that starts the stock client on
demand for Chromium; this plugin is how you configure and inspect it.

## Setup

```bash
# install the client first (NetBSD: pkgin install tor · FreeBSD: pkg install tor)

eva config set --force plugins.entries.tor.settings.exit_country NL      # optional
eva config set --force plugins.entries.tor.settings.bridges '["obfs4 192.0.2.1:443 CERT iat-mode=0"]'

eva tor apply --restart
eva tor status
eva tor bootstrap
```

## CLI

```bash
eva tor status        # installed? listening on SOCKS? bootstrap %?
eva tor start         # service tor onestart, waits for the SOCKS listener
eva tor stop          # service tor onestop
eva tor apply         # render + verify + install the fragment (--restart optional)
eva tor bootstrap     # wait for circuits (bootstrap 100%) via the control port
```

`--json` works on every command.

## Tools (toolset `tor`)

| Tool | Purpose |
|---|---|
| `tor_status` | Version, SOCKS listener, control-port bootstrap/version |
| `tor_start` / `tor_stop` | Service onestart/onestop with listener verification |
| `tor_apply` | Render settings → verified fragment → `%include` (optional restart) |
| `tor_bootstrap` | Poll the control port until bootstrap reaches 100% |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `socks_port` | `9050` | Loopback SOCKS port (0 disables) |
| `control_port` | `9051` | Loopback control port, cookie auth (0 disables) |
| `exit_country` | `""` | Two-letter exit country (`ExitNodes {CC}` + `StrictNodes 1`) |
| `bridges` | `[]` | Bridge lines, e.g. `obfs4 <addr> <fingerprint> cert=… iat-mode=0` |
| `config_dir` | auto | Torrc directory (`/usr/pkg/etc/tor`, `/usr/local/etc/tor`, or `/etc/tor`) |

## Behaviour & safety

- The fragment is fully regenerated on every `apply` — edit settings, not the file.
- `%include` is added to the main torrc exactly once; your own torrc content is preserved.
- `apply` without `--restart` never touches the running daemon.
- Adamantium's transparent Tor (its own torrc, ipfw rules and VM routing) is untouched: this
  plugin manages only the standard tor service fragment.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

84 offline tests (fake service runner, real loopback socket check in the original
suite, fake control-port socket): settings validation (port bounds, exit-country
codes, bridge lines), fragment rendering (secret-free, disabled-port omissions),
verify-before-install gating (a rejected render changes neither the installed
fragment nor torrc), idempotent `%include`, start/stop service argv and error
surfacing, control-port bootstrap/cookie parsing, and the CLI + tools.
