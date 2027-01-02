# Object Recognizer

Object detection intake and query layer for Eva. Detections can be supplied directly as JSON
or come from an optional HTTP detector sidecar; results are stored locally with camera, frame
id, label, confidence, normalized bounding box and attributes.

## Install

```sh
eva plugins install object-recognizer
eva plugins enable object-recognizer
```

Requires Eva 1.1+; pure Python standard library (no model, no numpy, no GPU).

## Tools (toolset `objects`)

| Tool | Purpose |
|---|---|
| `object_detect` | Store detections from a manual JSON list or the configured HTTP backend (`camera`, `frame_id`, `frame_path`, `at`, `backend`, `min_confidence`) |
| `object_events` | Query stored detections by `camera`, `label`, `min_confidence`, `since`, `until`, `limit` |
| `object_summary` | Counts per label, average confidence, last detection (optional `since`) |
| `object_status` | Backend, URL configured, thresholds, labels/cameras seen, DB path |

CLI: `eva objects status | detect | events | summary`.

## Detection Payload

```json
{"label": "person", "confidence": 0.92, "bbox": [0.1, 0.1, 0.2, 0.4],
 "attributes": {"color": "blue"}}
```

- `label` is required; `confidence` is 0–1 (default 0.5); `bbox` is `[x, y, w, h]` normalized
  0–1 or omitted; `attributes` is an object.
- Detections below `min_confidence` or outside `allowed_labels` are skipped and counted.

## Backends

- **manual** (default): callers pass `detections`.
- **http**: set `backend: http` and `http_url` to a detector sidecar that accepts
  `{camera, frame_id, frame_path}` (POST JSON) and returns `{detections: [...]}`. Timeout via
  `http_timeout`. The URL is operator-configured, never taken from tool arguments.

## Settings (`plugins.entries.object-recognizer.settings`)

| Key | Default | Notes |
|---|---|---|
| `backend` | `manual` | `manual` or `http` |
| `http_url` | `""` | Detector endpoint for `http` backend |
| `http_timeout` | `10` | Request timeout seconds (1–120) |
| `min_confidence` | `0.35` | Below this detections are skipped |
| `allowed_labels` | `""` | Comma allow-list; empty accepts all |

## Storage

`objects.db` (SQLite) under Eva's plugin data directory, with indexes on time, label and camera.

## Privacy and Safety

- No telemetry, no cloud calls; `manual` never touches the network. `http` sends metadata (not
  pixels unless the frame path is reachable by the sidecar) only to the configured URL.
- Detections can encode personal context — don't paste them into shared notes without need.
- This app does not detect from pixels itself; labels come from a trusted detector.

## Tests

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/object-recognizer/tests -q
```

## Related

Skills: `object-recognizer-ops`, `vision-pipeline-ops`, `sentinel-bridge-ops`. Apps:
`camera-gateway`, `tracker`, `vision-sidecar`.
