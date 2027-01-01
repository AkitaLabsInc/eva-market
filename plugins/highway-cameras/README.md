# Highway Cameras

Ontario 511 highway camera search, proximity lookup, camera details and JPEG snapshots
for Eva — a first-party plugin in the `AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `cameras`): `cameras_search`, `cameras_near`, `camera_snapshot`, `camera_info`
- **CLI**: `eva highway-cameras search | near | info | snapshot`
- **Source**: Ontario 511 public camera feed (`https://511on.ca`) — keyless by default,
  with optional `ONTARIO_511_API_KEY` for the documented developer API
- **Requires**: Eva `>=1.1.0`; Python standard library only (no third-party packages)

## Install

From the catalog (once published) or a local checkout:

```bash
eva plugins install highway-cameras --enable
```

## Data sources

| Purpose | Endpoint | Notes |
|---|---|---|
| Camera catalogue (default) | `POST https://511on.ca/List/GetData/Cameras` with JSON body `{"draw":1,"start":N,"length":100}` | Keyless. Paged 100 records at a time; the plugin loops `start` until `recordsTotal` (979 cameras today → 10 requests). |
| Camera catalogue (optional key) | `GET https://511on.ca/api/v2/get/cameras?key=…&format=json&lang=en` | The documented developer API. Used only when `ONTARIO_511_API_KEY` is set; returns all cameras in one response. |
| Snapshot | `GET https://511on.ca/map/Cctv/<image_id>` | `image/jpeg`. The `imageUrl` from the list feed (`/map/Cctv/<image_id>`) is always rebuilt on `https://511on.ca`; an arbitrary feed URL never redirects the plugin elsewhere. |
| Place geocoding (only for `cameras_near` with `place`) | `GET https://nominatim.openstreetmap.org/search?q=…&format=jsonv2&limit=1&addressdetails=1&accept-language=en` | OpenStreetMap Nominatim. Ontario (`countrycodes=ca`) is queried first; if it returns nothing the same query is retried worldwide, so near-border US places still resolve. |

The public list carries `id` (camera-site id), `sourceId`, `source`, `type`, `roadway`,
`direction`, `location`, a WKT point `latLng.geography.wellKnownText` (`POINT (lon lat)`,
note the lon/lat order), `county`, `region`, `lastUpdated` and
`images: [{id, description, imageUrl, disabled, blocked}]`. Every camera's `direction` is
currently `Unknown` and `city` is null in the live feed, so geography is exposed through
`county` and `region`. The developer API serves the same camera-site ids under `Id`,
`Latitude`, `Longitude`, `Location`, `Roadway`, `SourceId` and
`Views: [{Id, Url, Status, Description}]`; both shapes are normalised to one internal
record (`sources.py`).

## Tools

All tool responses include `attribution: "Ontario 511 (https://511on.ca) — Open
Government Licence - Ontario"` and a `catalog` block:
`{source ("public_list" | "api_v2"), fetched_at, cache_age_seconds, cached, stale,
cache_error, notice, record_count, skipped_records}`. `notice` records a developer-API
failure and keyless fallback; it never contains the key.

A camera object (as returned by search and near) is:

```json
{
  "id": 157,
  "source_id": "ER-7",
  "source": "RWIS (MTO)",
  "type": "RWIS",
  "roadway": "Highway 401",
  "direction": "Unknown",
  "location": "Highway 401 near Quinte West RR 33",
  "county": "Hastings",
  "region": "Eastern",
  "latitude": 44.123,
  "longitude": -77.456,
  "view_count": 3,
  "available_view_count": 3,
  "default_image_id": 454,
  "views": [
    {"image_id": 454, "description": "Looking Down", "image_url": "https://511on.ca/map/Cctv/454", "available": true, "disabled": false, "blocked": false}
  ]
}
```

`views[].description` is often `null` (the feed leaves it blank for many cameras).
`available` is false for disabled/blocked views or a view without a usable
`/map/Cctv/<digits>` URL; unavailable views are never downloaded.

### `cameras_search`

Search the camera catalogue by roadway, location words or free text.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string \| null | `null` | Free text scored against location, `roadway location`, source id, roadway, county, region, feed source and view descriptions. Results are ranked by match strength. |
| `roadway` | string \| null | `null` | Roadway filter, e.g. `Highway 401`, `401`, `QEW`, `Gardiner Expressway`. Every word must match a roadway word; numeric fragments match exactly (`4` does not match `Highway 401`). |
| `location` | string \| null | `null` | Every word must appear in the location text, e.g. `Thompson Road`. |
| `region` | string \| null | `null` | One of `Central`, `Eastern`, `Northeastern`, `Northwestern`, `Southwestern` (case-insensitive). |
| `county` | string \| null | `null` | Every word must appear in the county name, e.g. `Niagara`, `Simcoe`. |
| `limit` | int 1–200 | `25` | Maximum cameras returned. |
| `offset` | int ≥ 0 | `0` | Matching cameras to skip (paging). |
| `refresh` | bool | `false` | Bypass the cached catalogue and re-fetch it. |

Returns `{attribution, catalog, total_catalog, total, count, offset, limit, cameras}`.
`total` is the number of cameras matching all filters before `offset`/`limit`; `count` is
`len(cameras)`. With no filters the catalogue is listed in roadway/location/id order.

### `cameras_near`

Cameras within a great-circle radius of a place name or a coordinate.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `place` | string \| null | `null` | Place name geocoded with OpenStreetMap Nominatim (Ontario first, then worldwide). Provide either `place` OR both `lat` and `lon`. |
| `lat` | float -90–90 | `null` | Latitude, decimal degrees north. Needs `lon`. |
| `lon` | float -180–180 | `null` | Longitude, decimal degrees east. Needs `lat`. |
| `radius_km` | float 0.5–500 | `25` | Search radius in kilometres. |
| `limit` | int 1–200 | `20` | Maximum cameras returned, nearest first. |
| `refresh` | bool | `false` | Bypass cached catalogue and cached geocode. |

Returns `{attribution, geocode_attribution, catalog, place, resolved_place, latitude,
longitude, radius_km, total_catalog, total, count, cameras}`. Each camera also has
`distance_km` (haversine, rounded to 2 decimals; straight-line, not driving distance).
`resolved_place` is `{display_name, latitude, longitude, source: "nominatim", cached}`
when `place` was used and `null` for explicit coordinates. When `place` is used the result
carries the Nominatim attribution `geocode_attribution:
"© OpenStreetMap contributors (Nominatim, ODbL)"`. Geocoding resolves to a place's mapped
centre, so results near the edge of a large municipality can be approximate.

### `camera_info`

Details and the full view list for one camera.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `camera` | string \| int | required | Camera-site id (`157` / `'157'`), source id (`'CR-1'`), view image id when no site id matches (`'1373'`), or a name/location fragment (`'QEW West of Thompson Road'`). |
| `refresh` | bool | `false` | Bypass the cached catalogue. |

Returns `{attribution, catalog, matched_by, id, source_id, source, type, roadway,
direction, location, county, region, state, country, latitude, longitude, last_updated,
view_count, available_view_count, default_image_id, views}`. `matched_by` is `site_id`,
`source_id`, `image_id` or `name` (plus `matched_image_id` for the image-id case).

### `camera_snapshot`

Download the current JPEG for one camera view into the plugin data directory.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `camera` | string \| int | required | Camera-site id, source id, view image id when no site id matches, or a name/location fragment. A bare number is matched to camera-site ids first, then view image ids. |
| `image_id` | int ≥ 1 | `null` | Exact view image id (from `camera_info` / `cameras_search` `views[].image_id`). |
| `view` | string \| null | `null` | View description fragment, e.g. `Looking North`, `Looking West`, `Toronto Bound`. `image_id` and `view` are mutually exclusive. |
| `refresh` | bool | `false` | Bypass the cached catalogue. |

Only JPEG responses are accepted: the content type must start with `image/` (when
present) and the body must begin with the JPEG SOI marker (`FF D8 FF`); otherwise the call
fails with `bad_image`. The file is written atomically to
`<services.data_dir>/snapshots/camera-<camera_id>-view-<image_id>-<UTC timestamp>.jpg`
(`YYYYMMDDTHHMMSSZ`) and the absolute path is returned:

```
{attribution, catalog, camera_id, source_id, roadway, location, county, region,
 matched_by, image_id, view_description, image_url, path, bytes, content_type, fetched_at}
```

The download honours `services.http`'s network policy (12 MiB body cap, HTTPS only,
511on.ca allow-list). Feeds are live: a snapshot is whatever Ontario 511 was serving at
`fetched_at`, which can be dark, occluded, stale or offline.

## Identifying cameras and views

- **Camera-site id** is the `id` field returned by the list feed (`157`). It identifies the
  physical camera site; `camera_snapshot(camera="157")` and `camera_info(camera="157")`
  both accept it.
- **View image id** is the `id` inside `images[]` (`455`); the snapshot URL is
  `/map/Cctv/<image_id>`. Many sites have several views (e.g. `Looking Down`, `Looking
  North`, `Looking South`, `Toronto Bound`), and a few have a single undescribed view.
- A **bare numeric reference** is matched to camera-site ids first and only falls back to
  view image ids when no site has that id — the two namespaces overlap (site `1` and image
  `1` are different objects). Pass `image_id` explicitly to select a view without
  ambiguity.
- **Name lookup** checks the source id (case-insensitive) and then scores the reference
  across location, joined roadway+location, roadway, county and region. A clear top score
  wins; a near tie (within 6 points), such as the two physically distinct cameras both
  named `Highway 401 and Gardiners Road` (#728 and #729), returns an `ambiguous` tool
  error listing the candidates. Unknown names return `not_found`.
- Without `image_id`/`view`, `camera_snapshot` fetches the first available view in feed
  order. That is often `Looking Down`, not a direction of travel — pass `view` (e.g.
  `Looking West`) when the user wants a specific direction.
- Disabled or blocked views can still be listed by `camera_info` / `cameras_search` but
  are never downloaded; asking for one explicitly returns `image_unavailable`.

## Error reasons (`ToolError.details.reason`)

`invalid_arguments`, `not_found`, `ambiguous`, `view_not_found`, `view_ambiguous`,
`image_unavailable`, `no_available_image`, `place_not_found`, `geocode_failed`,
`bad_image`, `write_failed`, `data_dir_unavailable`, `rate_limit`, `refused`,
`bad_upstream_response`, `too_large`, `upstream`. No error message includes the developer
key or a raw upstream URL.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `catalog_cache_ttl_seconds` | `21600` | Seconds the normalised camera catalogue stays in profile plugin state before refetching (0–604800; `0` disables caching). |
| `geocode_cache_ttl_seconds` | `2592000` | Seconds a Nominatim place lookup stays cached (0–31536000; `0` disables). Default 30 days. |
| `request_timeout_seconds` | `15` | Per-request HTTP timeout in seconds (1–120). |

```bash
eva config set --force plugins.entries.highway-cameras.settings.catalog_cache_ttl_seconds 3600
```

`ONTARIO_511_API_KEY` is an optional secret, not a setting. It is declared in
`plugin.yaml` `optional_env`, read through Eva secrets (the profile `.env`), and sent only
as the `key` query parameter of the 511on.ca developer API request. It is never logged or
echoed, including on failure.

## Data sources and disclosure

- **Attribution**: Ontario 511, Open Government Licence - Ontario. Every tool result, CLI
  description and this README carry that credit. **No Ontario 511 logo is used, bundled or
  implied**; the plugin only reports the feed's camera metadata and images.
- **Optional API key**: without `ONTARIO_511_API_KEY` the plugin uses only the keyless
  public camera list (`POST /List/GetData/Cameras`, 10 requests for the full catalogue).
  With the key set it first tries `GET /api/v2/get/cameras` (one request); if that request
  fails for any reason it falls back to the public list and records the reason in
  `catalog.notice`. The key appears only in the request URL to 511on.ca; transport errors
  clip/redact details and never include URLs.
- **Geocoding**: `cameras_near(place=...)` sends the place text to OpenStreetMap
  Nominatim and carries `© OpenStreetMap contributors (Nominatim, ODbL)`. No other
  personal data is sent; explicit `lat`/`lon` calls do not contact Nominatim.
- **Network**: HTTPS only, hosts allowlisted per call (`511on.ca`,
  `nominatim.openstreetmap.org`), standard port, no redirects followed. Requests go
  through Eva's `services.http` (profile network policy) and fall back to a stdlib
  `urllib` opener with a public-address guard only when no SDK HTTP service is present.
- **State**: the normalised catalogue and geocode results are cached in profile plugin
  state (`catalog`, `geocode`). The cache serves stale data labelled `stale: true` with
  `cache_error` when a refresh fails. A geocode cache is bounded to 500 entries.
- **Files**: the only writes are snapshot JPEGs under
  `<services.data_dir>/snapshots/`, one file per call, created atomically. Nothing is
  written elsewhere.
- **No subprocesses, no telemetry, no background jobs, no self-updating.**
- **Limits**: metadata and images are as published by Ontario 511 and may lag, omit
  cameras or be unavailable; use camera feeds as an informational aid, not for
  safety-critical, operational or legal decisions.

## Tests

The suite is fully offline: fixtures shaped like the documented feeds
(`tests/fixtures/README.md`) plus a `FakeHttp` stub — no network, no subprocesses.

```bash
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" \
  python -m pytest /srv/eva-market/plugins/highway-cameras/tests -q
```

Coverage: list paging and normalisation, WKT/image-URL handling, developer-API shape and
fallback, cache hit/expiry/refresh/stale behaviour, every search filter and pagination,
proximity (+ Nominatim Canada bias, worldwide retry, cache, errors), id/source/image/name
resolution incl. ambiguity, snapshot view selection, JPEG validation, atomic write and
write failure, transport retries/caps/guards/key non-leakage, every tool through
`TestHost` and the CLI.

## Platform notes

Pure Python standard library, no OS-specific code. Works on Linux, macOS, Windows,
FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object, tool declarations, CLI commands |
| `tools.py` | `ToolParams` models and tool handlers |
| `service.py` | Catalogue cache, search, proximity, lookup, snapshot logic, `CameraServiceError` |
| `sources.py` | Endpoints, payload normalisation, text matching, haversine |
| `transport.py` | `services.http` first, guarded `urllib` fallback |
| `cli.py` | `eva highway-cameras …` formatting |
