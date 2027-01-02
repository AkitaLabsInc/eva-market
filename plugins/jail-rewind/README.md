# Jail Time Machine

One-command **ZFS snapshots and undo for FreeBSD jails**.

Jail Time Machine resolves a jail to its ZFS dataset (running path from `jls`,
or the `path` in `jail.conf`), takes `rewind-<timestamp>` snapshots with
optional notes, shows the snapshot timeline, prunes old snapshots, and rolls a
dataset back to a snapshot — stopping the jail first when it is running and
starting it again afterwards.

Pairs with [Jail Warden](../jail-warden/README.md): turn on `snapshot_before_stop`
there and every stop leaves a `rewind-…` snapshot here to go back to.

FreeBSD + ZFS only. On other systems the tools stay hidden.

## Compatibility

FreeBSD + ZFS, including **Akita Labs Adamantium**
(https://github.com/AkitaLabsInc/Adamantium) — its kernel reports FreeBSD and
ZFS boot environments/snapshots work the same. Standard library only: no
packages to install.

### On Adamantium

- Rollback stops the jail before `zfs rollback` and starts it afterwards using
  the same sequence as Jail Warden: `desktopctl jail stop NAME JID` /
  `desktopctl jail start NAME` when `desktopctl` exists and
  `/etc/jail.conf.d/NAME.conf` is present, then `service jail stop|start`,
  `service jail onestop|onestart` (Adamantium keeps `jail_enable` off, so
  `onestart` is the rc path that works), then `jail -r` / `jail -c NAME`.
- Snapshots are taken with `zfs(8)` directly; Adamantium's storage page
  (`adam zfs …` / `adamantiumctl zfs …`) wraps the same operations.
- Adamantium's app manager is `sudo adam apps install NAME`; nothing to install
  for this plugin.

## CLI

```bash
eva jail-rewind snapshots web
eva jail-rewind snapshot web --note "before upgrade"
eva jail-rewind timeline web
eva jail-rewind restore web rewind-20261231-193045 --yes    # destructive: newer snapshots go
eva jail-rewind prune web --keep 5
```

`--json` works on every command. `restore` without `--yes` only prints what it
would do (and exits 1).

## Tools (toolset `jail-rewind`)

| Tool | Purpose |
|---|---|
| `jail_snapshots` | List the dataset's snapshots (oldest first), `ours` flagged, notes attached |
| `jail_snapshot` | Take a `rewind-YYYYMMDD-HHMMSS` snapshot, optional `note` |
| `jail_restore` | Roll the dataset back to a snapshot (stops/restarts the jail if running) |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `jail_conf` | `/etc/jail.conf` | Main jail config (for jails that are not running) |
| `jail_conf_d` | `/etc/jail.conf.d` | Directory of `*.conf` jail definitions |
| `keep` | `10` | How many `rewind-*` snapshots `prune` keeps per dataset |

## Behaviour

- Snapshots of this plugin are named `rewind-YYYYMMDD-HHMMSS` (a `-2` suffix
  avoids collisions inside the same second). Other snapshots on the dataset are
  listed but never pruned or mistaken for ours.
- Notes are stored in plugin state, keyed by the full `dataset@snapshot` name.
- `restore` accepts the snapshot name or a unique prefix (and a full
  `dataset@snapshot` string). Ambiguous prefixes are refused.
- Rollback uses `zfs rollback -r dataset@snapshot`: **newer snapshots are
  destroyed**. If the jail was running it is stopped first (service jail stop,
  else `jail -r`) and started again afterwards (service jail start, else
  `jail -c NAME`); the result says whether it restarted.
- `prune` only touches `rewind-*` snapshots and keeps the newest *keep*.

## Tests

```bash
uv run --python "$(command -v python3.14)" --with pytest pytest -q tests
```

Twenty-seven offline tests drive the service through the in-memory FreeBSD simulator:
snapshot creation + notes (including same-second name collisions and the notes
cap), timeline order/flags, dataset resolution (running path wins, jls-failure
fallback), rollback of a running jail (stop → rollback → start order, newer
snapshots destroyed), stopped-jail rollback, unknown/ambiguous/empty snapshot
refusals that leave a running jail untouched, rollback-failure restart,
restart-failure warning, stop-failure refusal to roll back, prune retention
(keep bounds, explicit keep, destroy-failure honesty, manual snapshots always
left alone), tool `ToolError` returns, and the CLI + tools through
`hermes_sdk.testing.TestHost`.
