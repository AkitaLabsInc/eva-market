# Object Tracker

Multi-object tracking over frames for Eva. Feed one frame's detections at a time; the tracker
associates them with active tracks per camera and label (IoU, with centroid-distance fallback),
keeps a centroid path, counts hits/misses and marks unmatched tracks lost after `max_age`
updates.

## Install

```sh
eva plugins install tracker
eva plugins enable tracker
```

Requires Eva 1.1+; pure Python standard library.

## Tools (toolset `tracker`)

| Tool | Purpose |
|---|---|
| `track_update` | Feed detections for one frame: `camera`, `detections` (`[{label, bbox, confidence?, attributes?}]`), optional `at`; returns matched/created/missed/lost ids and active count |
| `track_list` | List tracks by `camera`, `label`, `state` (`active`/`lost`/`all`), `limit`; includes path and dwell seconds |
| `track_get` | One track with its full path and timestamps |
| `track_summary` | Counts by state and label, active/lost totals, average dwell |
| `track_reset` | Remove tracks (optionally one camera or state) |

CLI: `eva tracker summary | update | list | get | reset`.

## Association Rules

- Only tracks with the same label are matched.
- A pair matches when IoU ≥ `iou_threshold`; otherwise when normalized centroid distance
  ≤ `max_distance` (set 0 to disable).
- Greedy assignment by best score, one-to-one per update.
- Unmatched active tracks gain a miss; exceeding `max_age` moves them to `lost` and sets
  `ended_at`. Lost tracks stay queryable as history.

## Settings (`plugins.entries.tracker.settings`)

| Key | Default | Notes |
|---|---|---|
| `iou_threshold` | `0.3` | Minimum IoU for a direct match (0–1) |
| `max_age` | `5` | Missed updates before a track becomes lost (1–100) |
| `max_distance` | `0.15` | Centroid fallback distance, normalized (0 disables) |

## Storage

`tracker.db` (SQLite) under Eva's plugin data directory: one row per track with bbox, path,
state, hits/misses, confidence, attributes, timestamps.

## Practices and Limits

- Call `track_update` once per frame per camera; skipped frames age tracks faster because misses
  count per update.
- Normalize bboxes to 0–1 and keep labels stable between frames.
- No pixels are processed and nothing leaves the machine; tracker ids are local.
- `track_reset` is destructive — filter by camera/state or confirm first.

## Tests

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/tracker/tests -q
```

## Related

Skills: `tracker-ops`, `vision-pipeline-ops`, `sentinel-bridge-ops`. Apps: `camera-gateway`,
`object-recognizer`.
