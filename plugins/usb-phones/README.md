# usb-phones

Eva plugin `usb-phones` — see, inspect and (on explicit, confirmed calls) copy files from a
phone connected over USB. Android phones use `adb`; iPhones use `libimobiledevice`
(listing/info only).

Host tools are **not** bundled and nothing is installed for you. If `adb` / `idevice_id`
are missing, every call degrades to a clear "tool not installed" error with a per-OS
install hint — never a traceback. Check with `eva phone status` first.

## Tools (toolset `usb_phones`)

| Tool | Arguments | Returns |
| --- | --- | --- |
| `phone_list` | — | `{count, phones[{serial, platform, state, model?, product?, device?}], tools{adb, idevice_id}, notes[]}`. `state` is `device` / `unauthorized` / `offline` (Android) or `listed` (iOS). |
| `phone_info` | `serial?`, `platform` (`auto`/`android`/`ios`) | Android: manufacturer, model, device, Android version, SDK, build id via fixed `getprop` keys. iOS: device name, product type, iOS version, build (the device serial number from `ideviceinfo` is deliberately **not** returned). |
| `phone_files` | `path` (default `/sdcard`), `serial?`, `platform`, `limit?` | `{path, count, entries[], truncated, limit}` — hard-capped (setting `max_file_entries`, absolute max 500). Android only. |
| `phone_pull` | `device_path`, `local_path?`, `serial?`, `platform`, **`confirm=true` required** | Copies a device file/dir to this host with `adb pull`. `local_path` is a file path or an existing directory; omit it to pull into `<plugin data dir>/pulls/`. Returns `{device_path, local_path, size_bytes}`. |
| `phone_screenshot` | `serial?`, `platform` | Android: `adb exec-out screencap -p` saved as a PNG under `<plugin data dir>/screenshots/`. iOS: honest unsupported error. |
| `phone_status` | — | Availability, path, version and install hint for `adb`, `idevice_id`, `ideviceinfo`, `ifuse`, `scrcpy`, `gphoto2`, `mtp-detect`, plus `android_ready` / `ios_ready`. Never errors on missing tools. |

When exactly one phone is connected the serial may be omitted. With several phones,
pass the serial from `phone_list`.

## CLI (`eva phone …`)

```sh
eva phone status [--json]
eva phone list [--json]
eva phone info [--serial SERIAL] [--platform auto|android|ios] [--json]
eva phone files PATH [--serial SERIAL] [--platform auto|android|ios] [--limit N] [--json]
eva phone pull DEVICE_PATH [--local LOCAL_PATH] [--serial SERIAL] --confirm [--json]
eva phone screenshot [--serial SERIAL] [--platform auto|android|ios] [--json]
```

## Safety model

- **Fixed command templates only.** There is no parameter that accepts a shell string or
  an arbitrary adb subcommand. Callers supply only a validated serial, an absolute
  on-device path and a local destination; every subprocess is an argv list built in
  `service.py` and run with `shell=False`.
- **Serials** must match `^[A-Za-z0-9][A-Za-z0-9._:\-]*$` (no spaces, metacharacters or a
  leading `-`, so a serial can never become a flag).
- **Device paths** must be absolute with letters, digits and `._+-/` only — no `..`
  segments, spaces or shell metacharacters (e.g. `/sdcard/DCIM/photo.jpg` is fine,
  `/sdcard/../etc`, `/sdcard/a;b` and `/sdcard/$(id)` are refused).
- **Local destinations** for `phone_pull` must resolve inside the plugin data dir or the
  profile home (`$HERMES_HOME`). The `allow_external_destinations` setting (default
  `false`) is the explicit operator opt-in to arbitrary local paths.
- **`phone_pull` requires `confirm=true`** (CLI: `--confirm`). Without it nothing runs.
- **Screenshots are sensitive.** They are only captured on an explicit call and stored in
  the plugin data dir (`screenshots/`). Treat that folder like the phone's screen.

Settings (`plugins.entries.usb-phones.settings`): `allow_external_destinations` (bool,
default `false`), `max_file_entries` (int, default 200, hard max 500).

## Setup — Android

1. On the phone: **Settings → About phone → tap Build number 7×** to enable Developer
   options, then **Settings → System → Developer options → USB debugging: on**.
2. Unlock the phone and connect it by USB (data cable, not charge-only). It shows an
   **"Allow USB debugging?"** prompt with the host's RSA fingerprint — the owner unlocks
   and taps **Allow** (tick "Always allow from this computer" only if intended).
   Until then `phone_list` shows the device as `unauthorized`; this plugin never bypasses
   that prompt or any lock screen.
3. Install `adb` (see install hints from `eva phone status` / platform notes below),
   then verify with `eva phone list` — the phone should appear with state `device`.

## Setup — iOS

1. Unlock the iPhone and connect by USB. It shows a **"Trust This Computer?"** prompt —
   the owner enters their passcode and taps **Trust**. Pairing records are then managed by
   `usbmuxd` / libimobiledevice on the host; this plugin never pairs, trusts or mounts
   anything itself.
2. Install libimobiledevice (`idevice_id`, `ideviceinfo`), then `eva phone list` shows
   the UDID. `phone_info` works; file listing, pulling and screenshots are **not**
   supported for iOS (see Disclosure / fallback note).

## MTP / PTP fallback (manual, outside this plugin)

Devices that only expose MTP/PTP (and iOS photo/file access generally) are not handled by
this plugin — there is no MTP client in it. As a manual fallback the owner can use
`gphoto2` (PTP cameras/photos), `mtp-detect`/`simple-mtpfs`, or the desktop file manager's
MTP support, with the phone unlocked and set to its file-transfer mode. `phone_status`
reports whether `gphoto2` / `mtp-detect` exist on the host. Anything copied that way is
outside this plugin's validation and confirm gates.

## Platform notes

- **NetBSD (pkgsrc, verified by searching only — nothing was installed):** the pkgsrc
  package providing `adb` is **`android-tools-adb`** (there is no package literally named
  `platform-tools` in the search results); iOS support is the **`libimobiledevice`**
  package (with `libplist` / `libusbmuxd` dependencies); `gphoto2` is also available.
  In searches run on the reference host, `scrcpy`, `ifuse` and `mtp-detect` did not
  appear, so treat them per the generic hints from `phone_status`. USB devices on NetBSD
  also need the usual device-permissions for your user.
- **FreeBSD:** `pkg install android-tools libimobiledevice` (Adamantium: use the app
  catalog if the package is listed there).
- **Linux:** your distro's Android SDK Platform-Tools / `android-tools-adb` and
  `libimobiledevice-utils` packages.
- **macOS:** `brew install android-platform-tools libimobiledevice`.
- **Windows:** Android SDK Platform-Tools for `adb`; libimobiledevice via MSYS2.

## QEMU / VM note

A phone connected to a VM host is invisible inside the guest unless the USB device (or a
USB controller) is passed through to the guest (QEMU `-device usb-host` / libvirt USB
passthrough) with permissions for the user running the agent. If `phone_list` finds
nothing inside a VM, check passthrough on the host first — the plugin cannot see through
to host USB. (adb-over-network/TCP is intentionally not supported: serials here are
validated for USB-style identifiers only.)

## Tests (offline)

```sh
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest \
  --python /srv/eva-home/installs/<...>/environments/<...>/venv/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/usb-phones/tests -q
```

(pick the populated venv python that has pydantic — see the `eva` skill's
plugin-authoring notes). The suite runs against an in-memory adb/libimobiledevice
simulator: no phone, no USB and no host tools required.

## Disclosure

Subprocesses invoked (fixed argv templates, `shell=False`, no other commands anywhere):

- `adb devices -l` — list Android devices (`phone_list`).
- `adb [-s SERIAL] shell getprop <KEY>` — KEY from a fixed allowlist
  (`ro.product.manufacturer|model|device`, `ro.build.version.release|sdk`, `ro.build.id`)
  for `phone_info`.
- `adb [-s SERIAL] shell ls -1 -- <validated device path>` — `phone_files` (Android only).
- `adb [-s SERIAL] pull <validated device path> <local destination>` — `phone_pull`,
  Android only, only with `confirm=true`.
- `adb [-s SERIAL] exec-out screencap -p` — `phone_screenshot`, Android only; stdout bytes
  must start with the PNG magic or the call errors.
- `idevice_id -l` — list iOS UDIDs (`phone_list`).
- `ideviceinfo [-u UDID]` — `phone_info` for iOS (serial number field is not returned).
- `<tool> --version` for adb/idevice_id/ideviceinfo/ifuse/scrcpy/gphoto2/mtp-detect —
  read-only version probes in `phone_status` only.

Files written: pulled files under the plugin data dir `pulls/` (or the validated local
destination for a confirmed pull) and screenshots under the plugin data dir
`screenshots/`. Nothing else is written; no state database.

Device content is only moved **on explicit instructed calls**: a pull happens only when
`confirm=true` is passed, and a screenshot only when `phone_screenshot` is called.
Listing/info are read-only queries. No network access, no telemetry, no background
polling. The plugin never pairs/trusts a device, never prompts on the device, and never
bypasses a lock screen, USB-debugging authorization, factory-reset protection or iOS
trust pairing — the device owner performs those steps on the device itself.
