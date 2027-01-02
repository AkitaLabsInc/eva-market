# Plate Reader

Privacy-first license plate reading and watchlists for Eva. Plates are normalized to uppercase
alphanumerics and, by default (`store_mode: hashed`), stored as a salted SHA-256 hash plus a
masked display form unless the plate is on the local watch/allow/block list or `store_mode` is
`plain`.

## Install

```sh
eva plugins install plate-reader
eva plugins enable plate-reader
```

Requires Eva 1.1+; pure Python standard library. `plate_detect` optionally uses the local
`tesseract` binary for OCR; manual plate input needs no binary.

## Tools (toolset `plates`)

| Tool | Purpose |
|---|---|
| `plate_record` | Record a read (`plate`, optional `camera`, `frame_id`, `confidence`, `jurisdiction`, `bbox`, `image_path`, `at`) |
| `plate_detect` | OCR an image with tesseract (`frame_path`) or record manual `plates` strings |
| `plate_reads` | Query reads by `camera`, `plate` (matches hash), `watchlist_hit`, `since`, `until`, `limit` |
| `plate_summary` | Totals, unique plates, watchlist hits, repeat passes by hash, per-camera counts |
| `plate_watchlist` | `action`: `list`, `add`, `remove`; `plate`, `list_type` (`watch`/`allow`/`block`), `label`, `notes` |
| `plate_status` | Store mode, tesseract availability, counts, DB path |

CLI: `eva plates status | record | detect | reads | summary | watchlist`.

## Storage and Privacy Defaults

- Normalization: `ABC 123` / `abc-123` → `ABC123`; length 2–12 alphanumerics.
- **hashed** (default): `plate_hash = sha256(salt + ":" + normalized)[:24]`, plus
  `plate_masked` (e.g. `XY***7`). Queries by plate still match because normalization is
  deterministic.
- **plain** or any watchlist entry: normalized plate is stored readable; watchlist hits return
  `watchlist_hit: true`, `list_type` and the entry's `label`.
- `plate_summary` tracks repeats by hash; raw plates never appear in details for non-watchlisted
  vehicles.

## Settings (`plugins.entries.plate-reader.settings`)

| Key | Default | Notes |
|---|---|---|
| `store_mode` | `hashed` | `hashed` or `plain` |
| `hash_salt` | `eva-plate-reader` | Changing it breaks matching existing hashed reads |
| `tesseract_path` | `tesseract` | OCR executable |
| `ocr_timeout_seconds` | `10` | Timeout per OCR run |

`plate_detect` runs `tesseract <image> stdout --psm 7`, extracts plate-like tokens that include
at least one digit (4–10 chars), and stores them through the same privacy path. OCR is
heuristic — lower the recorded confidence for OCR results and let a person confirm before
acting. A watchlist hit is a pointer for review, not a legal conclusion. Follow local privacy
law and signage for plate collection.

## Tests

Offline (hash/mask, watchlist hit, plain mode, manual detect, real local OCR on a generated
image when pbmtext/pnmscale/tesseract are present):

```sh
uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/plate-reader/tests -q
```

## Related

Skills: `plate-reader-ops`, `vision-pipeline-ops`. Apps: `camera-gateway`, `sentinel-bridge`.
