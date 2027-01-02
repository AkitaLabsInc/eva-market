# Jail Warden

See and manage every **FreeBSD jail** on the host from chat or the shell.

Jail Warden reads live state from `jls(8)` and configured-but-stopped jails from
`jail.conf` + `jail.conf.d/*.conf`, then starts, stops, restarts or execs into
jails through the system's `service jail` script, Adamantium's `desktopctl`,
`jail -c` / `jail -r`. Optional ZFS snapshot before stopping a jail pairs with
Jail Time Machine.

FreeBSD only. On other systems the tools stay hidden.

## Compatibility

FreeBSD with `jail(8)`/`jls(8)`, including **Akita Labs Adamantium**
(https://github.com/AkitaLabsInc/Adamantium) — its kernel reports FreeBSD and
the jail tools behave the same. Standard library only: no packages to install.

### On Adamantium

- **Jail model.** Standalone jails are one file per jail in
  `/etc/jail.conf.d/NAME.conf`. The desktop starts and stops them through
  `desktopctl jail start NAME` / `desktopctl jail stop NAME JID`, which calls
  `service jail onestart NAME` and applies the host workload/CPU-binding policy
  (`/etc/bhyve/workloads.json`). `jail_enable` is off by default: plain
  `service jail start NAME` is refused with "Cannot 'start' jail… use
  'onestart'", so `onestart` is the reliable rc path.
- **What Jail Warden runs.**
  start: `desktopctl jail start NAME` (when `desktopctl` is installed and
  `/etc/jail.conf.d/NAME.conf` exists) → `service jail start NAME` →
  `service jail onestart NAME` → `jail -c NAME`.
  stop: `desktopctl jail stop NAME JID` → `service jail stop NAME` →
  `service jail onestop NAME` → `jail -r NAME`.
  Every attempt is verified with `jls` (rc.d exits 0 even when a jail does not
  start) and the result reports the `method` that worked.
- **App installs.** Adamantium disables the general FreeBSD package
  repositories; apps come from its signed catalog with
  `sudo adam apps install NAME` (`adam apps list`, `update`, `upgrade`,
  `status`, `trial`, `confirm`, `rollback`). Nothing to install for this
  plugin — it is standard library only.
- **Not covered here.** `adam update` / `adam upgrade` only report official
  Adamantium releases (upgrades use release media). ZFS work goes through
  `zfs(8)` (the storage page wraps it as `adam zfs …`).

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
- **Start/stop**: Adamantium `desktopctl jail start|stop` first when a
  `jail.conf.d` entry exists, then `service jail start|stop NAME`, then
  `service jail onestart|onestop NAME`, then `jail -c NAME` / `jail -r NAME`.
  Every step waits for `jls` to agree before returning.
- **ZFS usage** (optional): if the jail path sits on ZFS, `dataset_for_path`
  (`zfs list <path>`) finds the dataset and `zfs list -o used,avail` fills
  `used` / `avail`.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

Thirty-six offline tests drive the service through the in-memory FreeBSD simulator:
jls output variants (addresses, quoted paths, jid-only rows), jail.conf parsing
(defaults, wildcards, expansion, conf.d merging, quoted semicolons), name
validation before any command runs, list/status merging (running, configured,
foreign and jid-only jails, status by jid), start/stop/restart command
construction and fallbacks (service → onestart → `jail -c`, desktopctl),
snapshot-before-stop ordering and its skip cases, exec argv/output capping,
doctor failure reporting, tool `ToolError` returns, and the CLI + tools through
`hermes_sdk.testing.TestHost`.
