# removable-media

Eva plugin `removable-media` — safe handling of USB sticks, SD cards and other removable
media: enumerate, mount (gated, read-only by default), inventory, analyse, unmount.
Toolset `removable_media`; CLI `eva media …`. Stdlib only, no Python dependencies.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `media_list` | — | `platform`, `disks[]` (devices/partitions), `mounts[]`, `boot_devices`, enumeration source, notes |
| `media_info` | `target` (mountpoint or `/dev/…` device) | device, mountpoint, `filesystem_type`, `label` (where the host reports it), `size_bytes`/`used_bytes`/`free_bytes`, `mounted`, `read_only_mount` |
| `media_mount` | `device`, `mountpoint`, `fstype?`, `read_only=true`, `confirm=false` | mounted device/mountpoint, argv run. **Refused unless `confirm=true`.** |
| `media_unmount` | `target`, `confirm=false` | synced-first unmount. **Refused unless `confirm=true`.** |
| `media_inventory` | `path`, `max_entries=10000`, `max_seconds=30` | total files/dirs/bytes, `bytes_by_extension`, `files_by_extension`, `newest`/`oldest`, `truncated`, error samples |
| `media_analyze` | `path`, `max_media=50`, `max_seconds=120`, `max_entries=10000`, `hash_manifest=false` | ffprobe duration/streams/resolution for a capped audio/video subset, `suspicious[]` (report-only), optional SHA-256 `manifest_path`, duplicate-hash groups |
| `media_status` | — | availability of `lsblk`, `diskutil`, `udisksctl`, `mount`/`umount`/`sync`, `sysctl`, `disklabel`, `dkctl`, `ffprobe`/`ffmpeg`, plus BSD `mount_*` helpers and the denylist |

## CLI

```sh
eva media list [--json]
eva media info TARGET [--json]
eva media mount --device /dev/sd0d --mountpoint /mnt/usb [--fstype msdos] [--rw] --confirm [--json]
eva media unmount TARGET --confirm [--json]
eva media inventory PATH [--max-entries N] [--max-seconds N] [--json]
eva media analyze PATH [--max-media N] [--hash-manifest] [--json]
eva media status [--json]
```

Mounts are **read-only unless `--rw`/`read_only=false` is given**, and neither mount nor
unmount runs anything without the confirm flag.

### Safety denylist (mount and unmount)

Refused outright, before any command runs:

- mountpoints `/`, `/srv`, `/etc`, `/boot`, `/usr`, `/var`, `/root`, `/home` and the
  user's home directory;
- mounting over a path that is already a mountpoint;
- any device that is, or belongs to, the boot disk (the device mounted at `/`);
- a device currently mounted on a system path.

There is intentionally **no format, partition, or fsck tool** in this plugin. Those are
destructive, one-way operations an operator runs by hand after inspecting `media_list` /
`media_info` output — never autonomously.

## Platform notes

### NetBSD (primary)

- USB mass storage appears as `sdN` (kernel `umass`/`ums`); partitions are disklabel
  slices (`sd0a`, …) or GPT wedges (`dkN`, via `dkctl`). `media_list` reads
  `sysctl -n kern.disks` and falls back to `hw.disknames` (NetBSD 11 dropped
  `kern.disks`), then `disklabel <disk>` per disk.
- FAT media: `mount -t msdos` (the helper is `/sbin/mount_msdos`, **not**
  `mount_msdosfs` — that is the FreeBSD spelling). exFAT needs a helper the base system
  may not ship (`-t exfatfs`, e.g. pkgsrc/fuse); if `media status` shows no
  `mount_exfatfs`, that mount will fail with the kernel's own error — install the helper
  separately, never auto-run fsck on a card that fails to mount. fstype hints map
  `vfat`/`fat` → `msdos`, `exfat` → `exfatfs` on NetBSD.
- Always `eva media unmount … --confirm` (it `sync`s first) and only then physically
  remove the card/stick. Pulling media that is still mounted risks corrupting the card.

### Linux

Enumeration uses `lsblk -J` when present; fstype hints map `msdos` → `vfat`. For
unprivileged per-user mounts, `udisksctl mount -b /dev/… -o ro` is the desktop-friendly
alternative to a root `mount` — this plugin deliberately uses plain `mount` so the same
argv shape works everywhere; the denylist still applies.

### macOS

Enumeration uses `diskutil list -plist` (text `diskutil list` as fallback) when
`diskutil` is present; mounting uses the generic `mount -t … -o ro`, unmount uses
`diskutil unmount` (which syncs/ejects more politely than `umount`).

### Virtualised hosts (this VM)

A QEMU guest sees **no** USB/SD device unless the host passes one through
(`-device usb-storage` / `-drive if=none … -device usb-storage`, or a virtio-scsi/IDE
disk standing in for the card) or a card reader is attached on the host. On this
appliance `media_list` therefore typically shows only the system `ld`/`dk` disks — that
is the VM's device plumbing, not a plugin failure. Check `media status` for tool
availability and the hypervisor config for passthrough before debugging the plugin.

## Autonomous-use policy

- Setting `auto_analyze_on_mount` (default **false**,
  `eva config set --force plugins.entries.removable-media.settings.auto_analyze_on_mount true`)
  makes a confirmed mount also run a capped `media_analyze`. Keep it off for untrusted
  media: inventory/hash first, then decide.
- Instructed workflows that are safe to run autonomously once an operator has pointed
  the agent at specific media:
  - **Dedupe-hash ingest:** `media_analyze --hash-manifest` → group by `sha256` in the
    manifest to find duplicate photos/videos before copying anything anywhere.
  - **Photo/doc inventory into the library:** `media_inventory` + `media_analyze` to
    summarise a card (counts by extension, newest/oldest) before an instructed copy.
- Never auto-execute anything found on the media. Executable bits and suspicious
  extensions (`.exe`, `.scr`, `.bat`, `.ps1`, `.msi`, `.dmg`, `.pkg`, `.apk`, `.sh`, …)
  are listed in `suspicious[]` with `action: report_only` — the plugin never runs,
  deletes or quarantines them.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `auto_analyze_on_mount` | `false` | Run a capped `media_analyze` automatically after a confirmed mount |

## Disclosure

- **Commands run (local subprocesses, argv lists only, never a shell):** `sysctl`,
  `disklabel`, `lsblk`, `diskutil`, `mount`, `umount`, `sync`, `df`, `ffprobe`.
  `media_list` additionally tolerates missing tools and reports them in `notes`.
- **Files written:** only SHA-256 manifests (`manifests/manifest-<timestamp>.json`) under
  the plugin data directory, and only when `hash_manifest=true` is requested. Inventory
  and analysis are otherwise read-only; media content is never modified, copied out or
  uploaded. Hashes are of file contents the user already pointed the plugin at.
- **Network:** none. No telemetry, no model calls, no keys or secrets.
- **Mount/unmount** change kernel mount state on the host and are confirm-gated as
  described above; the denylist refuses system mounts and the boot disk even with
  `confirm=true`.

## Tests (offline)

Fixtures and a fake command runner only — the suite never mounts anything:

```sh
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python <populated venv>/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/removable-media/tests -q
```

Resolved populated venv on this host:
`/srv/eva-home/installs/c4b83665aad36203/environments/287b8834ab3840bbada057fcf608c3c9/venv/bin/python3.14`
(pick the venv that imports pydantic — see the plugin-authoring skill, §3).
