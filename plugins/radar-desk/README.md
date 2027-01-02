# radar-desk

Eva plugin `radar-desk` — RainViewer weather-radar metadata and slippy-map tile URLs. See `plugin.yaml`.

Tools (`radar-desk` toolset): `radar_status`, `radar_frames`, `radar_tile_url`.
CLI: `eva radar status|frames|tile`.

## Sources (verified live 2027-01-02)

| Source | Endpoint | Keyless | Observed |
| --- | --- | --- | --- |
| RainViewer Weather Maps metadata | `https://api.rainviewer.com/public/weather-maps.json` | yes | HTTP 200, JSON 818 bytes, `version` "2.0", `generated` 1798910429, `host` `https://tilecache.rainviewer.com`, `radar.past` 13 frames (~2 h at 10-minute steps), `radar.nowcast` `[]`, `satellite.infrared` `[]` |
| RainViewer radar tile | `https://tilecache.rainviewer.com{path}/{size}/{z}/{x}/{y}/{color}/{options}.png` | yes | HTTP 200 `image/png`; NYC z=7 x=37 y=48 scheme 2 options `1_1` ≈ 16 KB |
| RainViewer docs | `https://www.rainviewer.com/api.html`, `https://www.rainviewer.com/api/weather-maps-api.html`, `https://www.rainviewer.com/api/color-schemes.html` | yes | Current docs: past ~2 h in 10-minute steps, size 256 or 512, options `{smooth}_{snow}`, **max zoom 7**, color scheme table lists only **2 Universal Blue** |

Caveats from the live probe:

- **Zoom:** the docs state maximum zoom 7. Requests at zoom 8–12 still returned HTTP 200 but were tiny (1,370-byte) blank placeholder PNGs, so `radar_tile_url` accepts 1–10 as requested and adds a `warning` above 7.
- **Color schemes:** the current color-schemes page lists only scheme 2 (Universal Blue); probes of schemes 0–8 on the same tile returned byte-identical PNGs (same MD5). `radar_tile_url` accepts 1–8 (default 2) and adds a `color_note` when `color != 2`.
- **Nowcast:** `radar.nowcast` was empty on 2027-01-02. `radar_frames(kind="nowcast")` returns zero frames with a note; `radar_tile_url(kind="nowcast")` returns `ToolError` reason `not_found`.
- **Third-party service:** RainViewer is a commercial service (MeteoLab Inc.), not an official weather authority. The free public tier is best-effort for personal, educational and small community use; there is no fee or paid tier currently, no SLA, and no posted hard rate limit — cache and avoid hammering. High-volume or commercial use requires arranging terms with RainViewer.
- **Attribution:** mandatory — display "Weather data by RainViewer" with a link to `https://www.rainviewer.com/` wherever the imagery or data is shown.
- **No official status:** do not describe RainViewer as NWS, ECCC or any official weather service.

## Configuration

| Setting | Default | Purpose |
| --- | --- | --- |
| `request_timeout_seconds` | 15 | Per-request timeout (1–120 s). |

No API key, account, or secret is used.

## Behaviour notes

- `radar_status()`: no arguments, **no network**. Returns `{ok, plugin, version, keyless, coverage, sources, timeout_seconds, limits, attribution, safety, disclaimers, caveats, notes}` with the metadata URL, tile URL format, limits and caveats above.
- `radar_frames(kind?, limit?)`: reads `weather-maps.json` (client-side only; no imagery fetched). `kind` is `past`, `nowcast` or `all` (default `all`); `limit` is clipped to 1–30 (default 10). Returns `{ok, kind, limit, count, matched, available: {past, nowcast, satellite_infrared}, version, generated, generated_iso, latest, frames, host, source, url, docs, attribution, note, safety}`.
  - Each frame is `{time_unix, time_iso, path, kind, tile_url_template}` where `tile_url_template` is `{host}{path}/256/{z}/{x}/{y}/2/1_1.png`.
  - When `limit` is smaller than `matched`, the **most recent** frames are kept and returned oldest-to-newest. `latest` is the newest frame in the selected set (or null).
  - Frames with invalid timestamps or paths are skipped; a non-RainViewer `host` in the payload falls back to `https://tilecache.rainviewer.com`.
  - Errors: `invalid_kind`, `invalid_limit`, `network`, `http`, `rate_limited`, `bad_upstream_response`, `too_large`.
- `radar_tile_url(lat, lon, zoom?, size?, color?, smooth?, snow?, kind?)`: validates coordinates (lat −90..90, lon −180..180; non-numeric/NaN/booleans → `invalid_coordinates`), fetches fresh metadata, computes Web-Mercator tile x/y, and returns `{ok, requested, tile: {x, y, z}, frame: {time_unix, time_iso, path, kind}, host, path, timestamp, size, color, options, url, tile_url_template, source, attribution, docs, note, safety}` plus `warning` (zoom > 7) and `color_note` (color != 2).
  - Defaults: `zoom` 7, `size` 256 (or 512), `color` 2 (1–8), `smooth` true, `snow` true → options `1_1`, `kind` `all` (latest frame across past + nowcast).
  - `x = floor((lon + 180) / 360 * 2^z)`, `y = floor((1 − asinh(tan(lat)) / π) / 2 * 2^z)`, both clamped to `[0, 2^z − 1]`; latitude is clamped to ±85.05112878° for the Mercator step so poles never raise.
  - Invalid zoom/size/color/flag → `invalid_zoom`, `invalid_size`, `invalid_color`, `invalid_option`; no matching frame → `not_found`.
  - **URL metadata only** — the plugin never downloads, proxies, caches or stores tile images.

## Safety and attribution

RainViewer radar imagery is a third-party, best-effort composite for general situational awareness only — **not for aviation, marine navigation, severe-weather or life-safety decisions**. Official warnings from the relevant national weather service always prevail. Radar frames are timestamped snapshots with latency; an empty frame list or clear tile is not proof that no weather exists.

Show "Weather data by RainViewer" with a link to `https://www.rainviewer.com/` when using the data or tiles. Do not imply RainViewer endorsement.

## Transport and privacy

- Stdlib `urllib` only: HTTPS, descriptive User-Agent `Eva Radar Desk/0.1 (contact@example.invalid)`, per-request timeout, 2 MiB JSON cap, gzip bodies accepted.
- No API key, telemetry, subprocesses, extra dependencies or local files; requests go only to `api.rainviewer.com` and `tilecache.rainviewer.com` over HTTPS.

## Tests

Offline tests use an injected fake fetcher or a monkeypatched `urllib.request.urlopen`; no test touches the network. From the Eva checkout:

```
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/radar-desk/tests -q
```
