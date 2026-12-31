# Jail Warden

See and manage every **FreeBSD jail** on the host from chat or the shell.

Jail Warden reads live state from `jls(8)` and configured-but-stopped jails from
`jail.conf` + `jail.conf.d/*.conf`, then starts, stops, restarts or execs into
jails through the system's `service jail` script (falling back to `jail -c` /
`jail -r`). Optional ZFS snapshot before stopping a jail pairs with Jail Time
Machine.

FreeBSD only. On other systems the tools stay hidden.

## Compatibility

FreeBSD with `jail(8)`/`jls(8)`, including **Akita Labs Adamantium**
(https://github.com/AkitaLabsInc/Adamantium) — its kernel reports FreeBSD and
the jail tools behave the same. Standard library only: no packages to install.

## CLI

```bash
eva jail-warden list                     # running + configured jails
eva jail-warden status web               # jid, hostname, path, addresses, ZFS usage
eva jail-warden start web
eva jail-warden stop web
eva jail-warden restart web
eva jail-warden exec web "uname -a"      # jexec web /bin/sh -c "…"
eva jail-warden doctor                   # host + jail.conf parse check
```

`--json` works on every command.

## Tools (toolset `jail`)

| Tool | Purpose |
|---|---|
| `jail_list` | Running (jls) + configured (jail.conf) jails |
| `jail_status` | One jail: state, jid, hostname, path, ip4/ip6, dataset usage |
| `jail_start` | Start a configured jail by name |
| `jail_stop` | Stop a running jail by name |
| `jail_restart` | Stop then start |
| `jail_exec` | Run a command inside a running jail (`jail`, `command`, `timeout`) |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `jail_conf` | `/etc/jail.conf` | Main jail config file |
| `jail_conf_d` | `/etc/jail.conf.d` | Directory of `*.conf` jail definitions |
| `snapshot_before_stop` | `false` | Take a ZFS snapshot `rewind-YYYYMMDD-HHMMSS` of the jail's dataset before stopping it (pairs with Jail Time Machine) |

## How it reads state

- **Running jails**: `jls -nq name jid host.hostname path ip4.addr ip6.addr`,
  parsed as `key=value` tokens (quotes aware).
- **Configured jails**: `jail.conf` and `jail.conf.d/*.conf` are parsed with
  jail.conf(5) rules — top-level defaults, `*` and `foo.*` wildcard blocks,
  `key = value;` and bare flags like `mount.devfs`, `#` comments and
  `$name` / `${name}` / user `$var` expansion. `.include` lines are skipped
  because the include directory is read directly.
- **Start/stop**: `service jail start|stop NAME` first; if the rc script is
  missing or fails, `jail -c NAME` / `jail -r NAME`. Both wait for `jls` to
  agree before returning.
- **ZFS usage** (optional): if the jail path sits on ZFS, `dataset_for_path`
  (`zfs list <path>`) finds the dataset and `zfs list -o used,avail` fills
  `used` / `avail`.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

Ten offline tests drive the service through the in-memory FreeBSD simulator:
jail.conf parsing (defaults, wildcards, expansion, conf.d), list/status
merging, start/stop/restart, service-failure fallback to `jail -c`, snapshot
before stop, exec (including timeout), doctor, and the CLI + tools through
`hermes_sdk.testing.TestHost`.
