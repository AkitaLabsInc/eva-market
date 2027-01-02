# Jailbox

Throwaway **FreeBSD jail sandboxes** for Eva, built from ZFS templates.

One command builds a template dataset from FreeBSD's `base.txz` and snapshots it
as `@base`. A run clones that snapshot to a fresh dataset, starts a persistent
jail on it, executes your command through `jexec`, then removes the jail and
destroys the clone. Boot takes milliseconds (a ZFS clone, not a copy) and every
run starts from the same clean state.

FreeBSD only. On other systems the tools stay hidden and the CLI says what this
host is.

## Compatibility

- **FreeBSD** — `eva jailbox init` uses `releases/amd64/<release>/base.txz`
  for `X.Y-RELEASE` and `snapshots/amd64/<release>/base.txz` for `X.Y-STABLE`
  or `X.Y-CURRENT`, trying the plain and the `amd64/amd64/` paths.
- **Akita Labs Adamantium** (https://github.com/AkitaLabsInc/Adamantium) — the
  FreeBSD-based Workstation/Core OS keeps the FreeBSD ABI, `jail(8)` and ZFS,
  so Jailbox works as-is:
  - Adamantium tracks FreeBSD 16.0-CURRENT and does not publish a `base.txz`
    for it, so run `eva jailbox init --release 15.2-RELEASE` (any release at or
    below your host's version works as a jail userland) or point `--base-txz`
    at a local archive.
  - Sandboxes are created directly with `jail -c name=jb-… path=…` — they do
    not need `/etc/jail.conf.d` entries and do not go through Adamantium's
    `desktopctl`/`hostbroker` policy. A running sandbox is visible in VM
    Center's jail list (no Start/Stop control) and disappears on teardown.
  - Adamantium's app manager is `sudo adam apps install NAME` (signed catalog;
    the general FreeBSD `pkg` repositories are disabled). Nothing to install
    for Jailbox — standard library only.
- Standard library only on every platform — no packages to install.

## Setup

```bash
eva config set --force plugins.entries.jailbox.settings.dataset zroot/jailbox
eva jailbox init                      # downloads base.txz for the host's uname -r
# or: eva jailbox init --release 15.2-RELEASE
# or: eva jailbox init --base-txz /path/to/base.txz
eva jailbox templates
```

`init` is idempotent-ish: it refuses to overwrite a template unless you pass
`--force`, creates `<dataset>/templates/<name>` (`zfs create -p`), extracts the
FreeBSD userland there, copies the host's `/etc/resolv.conf` into it, and takes
the `@base` snapshot that every run clones.

## Run

```bash
eva jailbox run 'uname -a'
eva jailbox run 'pkg info | head' --template base --network
eva jailbox run 'make test' --mount /usr/src/myproj:rw
eva jailbox run 'cat /mnt/myproj/README' --mount /usr/src/myproj --keep
eva jailbox status
eva jailbox destroy jb-20261231-193045-a1b2
eva jailbox gc
```

- The command is a single quoted string, run as `/bin/sh -c` inside the jail.
- **Network is off by default**: the jail is created with `vnet` and no
  interfaces (its own network stack, no connectivity). `--network` shares the
  host network stack instead.
- `--mount PATH[:ro|rw]` nullfs-mounts a host directory at `/mnt/<basename>`
  (read-only unless `:rw` is given); the command starts in the first mount.
- `--timeout N` (default from settings, 120 s) aborts the command; the jail is
  torn down either way.
- `--keep` leaves the jail and clone in place for inspection — clean up with
  `jailbox destroy` or `jailbox gc`.

## Tools (toolset `jailbox`)

| Tool | Purpose |
|---|---|
| `jailbox_run` | Run a command in a fresh sandbox (`command`, `template`, `network`, `timeout`, `mounts`, `keep`) |
| `jailbox_templates` | List templates and whether their `@base` snapshot is ready |
| `jailbox_status` | Dataset, templates, running sandboxes, leftover clones |
| `jailbox_gc` | Remove leftover `jb-*` jails and every clone under `runs/` |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `dataset` | `""` | ZFS dataset for `templates/` and `runs/` (e.g. `zroot/jailbox`) |
| `template` | `base` | Default template name |
| `timeout` | `120` | Default command timeout, seconds |
| `max_output` | `20000` | Max stdout/stderr characters returned per run |
| `network` | `false` | Default network mode (false = isolated VNET) |
| `keep_on_failure` | `false` | Keep the jail and clone when the command fails or times out |

## Requirements & behaviour

- FreeBSD with `zfs`, `jail`, `jexec`, `mount`(8); run as root.
- A template is `<dataset>/templates/<name>` with snapshot `@base`; clones go to
  `<dataset>/runs/<id>` and are mounted at `<dataset-mountpoint>/runs/<id>`.
- Each run creates a jail named `jb-<timestamp>-<rand>` with `persist`,
  `mount.devfs` and (unless networking is on) `vnet`.
- Teardown force-unmounts anything under the clone path, runs `jail -r`, then
  `zfs destroy -r -f`.
- `init` downloads `https://download.freebsd.org/releases/amd64/<release>/base.txz`
  unless `--base-txz` points at a local copy. No other network access; no
  telemetry, no background work.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

Forty offline tests drive the real service code through an in-memory FreeBSD
simulator (`tests/fake_freebsd.py`): template init (including missing-archive and
tar-failure cleanup, force rebuild), template listing/destroy, isolated runs with
exact clone/jail command construction, `--network` and nullfs mounts (exact argv,
modes, missing-source refusal), keep/destroy, timeout and failure handling
(including jail-create and mount failures cleaning up), `keep_on_failure`,
gc safety (templates and foreign jails untouched), status, tool `ToolError`
returns instead of raises, and the CLI + tools through
`hermes_sdk.testing.TestHost`. Pass them on a FreeBSD box too, then try
`eva jailbox init` + `eva jailbox run 'uname -a'` for the live check.
