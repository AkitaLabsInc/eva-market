# webcams

Eva plugin `webcams` — USB/UVC webcam discovery, probing and on-demand capture
(toolset `webcams`), plus the `eva webcam` CLI. This is the *hardware source* layer:
it finds attached UVC cameras and grabs a single PNG frame or a short MP4 clip on
explicit request. It is deliberately separate from camera-gateway
(the registry/frame store): register a webcam snapshot PNG there as a `file` camera to
feed the object/face/plate pipeline (see "Feeding camera-gateway" below).

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `webcam_list` | — | `{ok, ffmpeg_present, ffmpeg_path, platform, backend, backend_available, backends, devices[], count, notes}`. Never opens a camera. |
| `webcam_info` | `device` | Probe summary: `v4l2-ctl --all` fields (driver, card type, bus, capture size/format) when available, else an ffmpeg `-i` probe (input format, streams with codec/size/fps). |
| `webcam_snapshot` | `device`, optional `size` (`1280x720`) | `{ok, kind: "snapshot", device, path, at, size_bytes, requested_size}` — PNG under the plugin data dir `captures/`. |
| `webcam_clip` | `device`, `seconds` (1–60, default 5), optional `size` | `{ok, kind: "clip", device, path, at, size_bytes, seconds, requested_size}` — MP4 (libx264) under `clips/`. |
| `webcam_status` | — | `{ffmpeg_present, ffmpeg_version, platform, backend, backend_available, devices_found, video_nodes, v4l2_ctl_present, last_captures, data_dir, captures_dir, clips_dir}`. |

Device strings are allowlisted (no shell, no option injection): `/dev/videoN` or
`/dev/uvideoN` (Linux/BSD), a bare index or name (macOS avfoundation), or a
dshow name / `video=<name>` (Windows). Anything starting with `-`, containing
shell metacharacters, `://`, or path separators outside `/dev/...` is rejected.

## CLI

```
eva webcam list [--json]
eva webcam info DEVICE [--json]
eva webcam snapshot DEVICE [--size 1280x720] [--json]
eva webcam clip DEVICE [--seconds 5] [--size 1280x720] [--json]
eva webcam status [--json]
```

## Settings

Under `plugins.entries.webcams.settings`:

| Key | Default | Meaning |
| --- | --- | --- |
| `ffmpeg_path` | `ffmpeg` | ffmpeg binary for discovery/capture (plain name or absolute path; never a shell command). |
| `capture_timeout_seconds` | `20` | Snapshot timeout; clips get `seconds + timeout + 30`. Clamped 1–300. |

Requirements: `ffmpeg` on PATH (or set `ffmpeg_path`), built with the platform
capture device (below) and — for clips — the `libx264` encoder. `v4l2-ctl`
(from `v4l-utils`) is optional: when present it improves Linux/BSD names and
`webcam_info` detail; absence degrades gracefully to ffmpeg probing.

## Per-OS backends (what ffmpeg uses under the hood)

| OS | ffmpeg device | Discovery | Capture input |
| --- | --- | --- | --- |
| Linux | `video4linux2` (`v4l2`) | `/dev/video*` glob + `v4l2-ctl --list-devices` when present | `-f video4linux2 -i /dev/videoN` |
| FreeBSD / NetBSD / OpenBSD | `video4linux2` (where the ffmpeg build/POSIX layer provides it) | `/dev/video*` + `/dev/uvideo*` glob (+ `v4l2-ctl` if present) | `-f video4linux2 -i /dev/videoN` |
| macOS | `avfoundation` | `ffmpeg -f avfoundation -list_devices true -i ""` | `-f avfoundation -i <index-or-name>` |
| Windows | `dshow` | `ffmpeg -f dshow -list_devices true -i dummy` | `-f dshow -i video=<name>` |

Optional `-video_size WxH` is passed as an input option before `-i` on all backends.

## Logitech / UVC notes — picking the right node

UVC (USB Video Class) cameras are standardised, so no vendor driver is needed on
Linux/BSD/macOS/Windows. But many Logitech (and other) cameras expose **several**
video nodes for one physical device, e.g.:

- the main colour camera node (usually the lowest `/dev/videoN` for that camera),
- a second node for IR / depth / privacy-shutter modes,
- a metadata node that delivers no frames at all.

Practical rules:

1. Run `eva webcam list` and `webcam_info` on each node of a multi-node camera;
   the main node reports a real capture format (MJPEG/YUYV, sane resolutions).
2. Metadata/IR nodes often fail capture or return tiny/garbled frames — that is
   expected, not a plugin bug.
3. On macOS/Windows the enumerated name/index is unambiguous; prefer the exact
   name returned by `webcam_list` over guessing an index after replugging.

## NetBSD status on this host (honest)

Checked on the development VM (NetBSD 11.1, ffmpeg 8.1.4 at `/usr/pkg/bin/ffmpeg`):
ffmpeg *is* present and built with the `video4linux2,v4l2` demuxer (plus
`libx264`), but **no camera is usable**: `/dev/video0`–`/dev/video3` exist as
unconfigured placeholders (`Device not configured` when probed), there is no
`uvideo` device, no `v4l2-ctl`, and no USB camera in `dmesg`. Using a real webcam
on NetBSD needs (a) the in-kernel `uvideo` driver with the camera attached —
typically via QEMU USB passthrough (`-device usb-host` / `-chardev` passthrough
on the host side) — and (b) an ffmpeg build whose `video4linux2` device can open
the resulting node. Until both exist, `webcam_list` reports the raw nodes and
`webcam_status` reports `backend_available` from the build; captures fail with a
clear ffmpeg error instead of fabricated frames.

## Network camera sources (host-side webcam → guest VM)

When the camera lives on another machine — the classic case is a desktop Linux
host running a QEMU/BSD guest with no USB passthrough — stream it from the host
and reference it here in the explicit `url:` device form:

```bash
# on the host (e.g. CachyOS with the webcam on /dev/video0):
sudo pacman -S ustreamer
sudo ustreamer --device=/dev/video0 --resolution=1280x720 --quality=80 \
               --host=0.0.0.0 --port=8080
```

```bash
# in Eva (settings.sources, or inline as a device string):
eva config set --force plugins.entries.webcams.settings.sources '["url:http://<host>:8080/stream"]'
eva webcam list                                   # the stream appears as "network stream"
eva webcam snapshot 'url:http://<host>:8080/stream'
```

Under QEMU user networking the host is reachable from the guest at its default
gateway address (10.0.2.2). Raw scheme URLs without the `url:` prefix stay
rejected; only the explicit form validates (http/https, no credentials, sane
port). Network sources capture at the stream's native resolution — the `size`
option is a local-device hint and is ignored for them. Bind the host streamer to
an interface your firewall allows only from the VM segment; it serves anyone who
can reach the port.

## Feeding camera-gateway (the frame pipeline)

`webcams` does not edit camera-gateway. The clean handoff is its existing **`file`**
camera kind: a snapshot PNG is a plain file, so

```
eva webcam snapshot /dev/video0 --json     # → …/webcams/captures/video0-<stamp>.png
eva camera add desk-webcam --kind file --uri /path/to/that.png
eva camera snapshot desk-webcam            # ingests the frame into camera-gateway's store
```

From there the usual pipeline applies: object-recognizer / face-recognizer /
plate-reader tools consume camera-gateway frames, tracker links them, and
sentinel-bridge can turn perception rows into Sentinel events. Alternatively a
`/dev/videoN` can be registered directly as a camera-gateway `device` camera for
its own one-frame ffmpeg grabs — but `webcams` adds discovery, probing, named-node
selection and clips on top.

## Disclosure (privacy)

- **Capture only on explicit call.** `webcam_snapshot`/`webcam_clip` (and their CLI
  forms) are the only paths that open a camera. Listing and probing do not record;
  `webcam_list` never opens a device, and `webcam_info`'s ffmpeg probe opens it
  only to read stream metadata. There is no background/continuous recording, no
  scheduled capture, and no streaming server in this plugin.
- **Expect a camera indicator.** On most hardware the camera LED lights whenever
  the device is open, including during `webcam_info` probes. Do not use this
  plugin to record people without their knowledge; in shared spaces prefer
  snapshot-on-request over clips, and say so out loud before capturing.
- **Where files live.** PNGs go to `<plugin data dir>/captures/`, MP4s to
  `clips/`, and a `captures.json` log (device, path, time, size — no image data)
  sits beside them. Nothing is uploaded: no network calls, no telemetry, no
  model calls. ffmpeg/`v4l2-ctl` run locally as argv subprocesses only.
- **Deleting captures.** Delete files under `captures/` and `clips/` directly, or
  remove the whole plugin data directory (`webcams` under the profile's
  `plugin-data/`) plus any copies ingested into camera-gateway (`eva camera
  remove <id>` deletes that camera's stored frames). `captures.json` is rewritten
  on the next capture after manual cleanup if it becomes stale.
- **Retention is the operator's job.** This plugin never prunes captures on its
  own. If you feed frames into camera-gateway, its `camera_prune` retention
  applies to the ingested copies, not to the PNGs here.

## Tests

Offline only — parsers run on fixtures, capture paths run against a fake ffmpeg
runner; no real camera is ever opened:

```
cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project \
  --with pytest --python <populated venv python3.14> \
  python -m pytest /srv/eva-market/plugins/webcams/tests -q
```
