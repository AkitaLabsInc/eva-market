# Camera Gateway

General camera registry, snapshot capture and frame retention for Eva. It is the frame source
for the vision apps (Object Recognizer, Tracker, Plate Reader, Face Recognizer) and works
without a radio, a model or a camera library.

## Install

```sh
eva plugins install camera-gateway
eva plugins enable camera-gateway
```

Requires Eva 1.1+; pure Python standard library. RTSP/device capture uses the `ffmpeg` binary
when available; `sim` and `file` sources never call it.

## Tools (toolset `camera`)

| Tool | Purpose |
|---|---|
| `camera_add` | Register a camera (`sim`, `file`, `rtsp` or `device`), optional `zone` + `meta`; id is a slug of the name |
| `camera_list` | List cameras with kind, URI, zone, last frame and last error |
| `camera_remove` | Remove a camera and its stored frames/files |
| `camera_snapshot` | Capture one frame and return `{id, camera_id, at, path, sha, width, height, size}` |
| `camera_frames` | List stored frames by camera, `since`, `limit` |
| `camera_health` | Per-camera age, stale flag, last error, healthy summary |
| `camera_prune` | Delete frames and files older than the retention window |

CLI: `eva camera status | list | add | remove | snapshot | frames | prune`.

## Sources

- **sim** — deterministic synthetic PPM frame (160×90) for tests and demos.
- **file** — copies an existing image file; PPM dimensions are parsed from the header.
- **rtsp / device** — captures one JPEG with `ffmpeg -i <uri> -frames:v 1` under the configured
  timeout. This is the only path that touches the network or spawns a process.

## Settings (`plugins.entries.camera-gateway.settings`)

| Key | Default | Notes |
|---|---|---|
| `retention_hours` | `24` | Used by `camera_prune` when no explicit hours are passed |
| `stale_seconds` | `300` | `camera_health` marks a camera stale when its last frame is older |
| `snapshot_timeout_seconds` | `15` | Timeout for `ffmpeg` capture |
| `ffmpeg_path` | `ffmpeg` | Executable name/path for rtsp/device capture |

## Storage

`cameras.db` (SQLite) and `frames/` live under Eva's plugin data directory. Each frame row
stores its SHA-256, size, dimensions, path and timestamp. Pruning removes both rows and files.
`camera_remove` deletes the camera's frames too — confirm before removing evidence.

## Privacy and Safety

- No telemetry, no model calls, no background polling; each snapshot is an explicit call.
- Do not put credentials with URLs in `meta`; RTSP URLs may include embedded credentials, so
  avoid echoing camera rows in shared output when they do.
- Frames may contain people or plates: follow local signage/law and the consent/hash rules of
  the downstream apps.

## Tests

Offline (sim/file sources, health/stale with injected clock, prune):

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/camera-gateway/tests -q
```

## Related

Skills: `camera-gateway-ops`, `vision-pipeline-ops`. Apps: `object-recognizer`, `tracker`,
`plate-reader`, `face-recognizer`.
