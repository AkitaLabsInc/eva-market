# Time Desk

Timezone lookup, conversion and meeting-overlap planning for Eva — a first-party
plugin in the `AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `time-desk`): `time_status`, `time_lookup`, `time_now`, `time_convert`, `time_overlap`
- **CLI**: `eva time status | lookup | now | convert | overlap`
- **Sources**: Open-Meteo Geocoding API (keyless) + Python `zoneinfo` / host IANA tz database
- **Requires**: Eva `>=1.1.0`; Python standard library only (`urllib`, `json`, `zoneinfo`)

## Install

```bash
eva plugins install time-desk --enable
```

Time conversions work offline; only `time_lookup` makes a network request.

## Tools

### `time_status`

No arguments and no network request. Reports geocoding endpoint, tz database
availability/version, limits, settings, attribution and caveats:

```json
{
  "ok": true,
  "sources": {
    "geocoding": {"endpoint": "https://geocoding-api.open-meteo.com/v1/search"},
    "timezones": {"backend": "zoneinfo.ZoneInfo", "zone_count": 598, "tzdb_version": "..."}
  },
  "limits": {
    "lookup_max_limit": 10,
    "convert_max_zones": 8,
    "overlap_min_zones": 2,
    "overlap_max_zones": 6
  },
  "live_verified": "2027-01-02"
}
```

### `time_lookup`

| Argument | Type | Notes |
|---|---|---|
| `place` | string, required | Place name or postal code, at least 2 characters; append `, Country`/`, Region` to disambiguate |
| `limit` | int, optional | 1–10 candidates; defaults to `default_lookup_limit` (5) |

Calls `GET https://geocoding-api.open-meteo.com/v1/search?name=&count=&language=&format=json`
(one request). Returns `{ok, provider, place, limit, count, results, source_url,
attribution, note}`. Each result is normalized to:

```json
{
  "name": "Toronto",
  "admin1": "Ontario",
  "country": "Canada",
  "country_code": "CA",
  "lat": 43.65333,
  "lon": -79.38389,
  "timezone": "America/Toronto",
  "population": 2794356
}
```

Missing optional fields are `null`. No results returns `count: 0` and `results: []`.

### `time_now`

| Argument | Type | Notes |
|---|---|---|
| `zone` | string, required | IANA zone, e.g. `America/Toronto` or `UTC` |

Local (`zoneinfo`, no network). Rejects invalid zone names with a `ToolError`
(`reason: invalid_zone`). Returns:

```json
{
  "ok": true,
  "zone": "America/Toronto",
  "local_time": "2027-01-02T07:00:00-05:00",
  "utc_time": "2027-01-02T12:00:00+00:00",
  "utc_offset": "-05:00",
  "offset_minutes": -300,
  "abbreviation": "EST",
  "date": "2027-01-02",
  "weekday": "Saturday"
}
```

### `time_convert`

| Argument | Type | Notes |
|---|---|---|
| `when` | string, required | ISO 8601 datetime; naive = wall time in `from_zone`; `Z`/offset = absolute instant |
| `from_zone` | string, required | Source IANA zone |
| `to_zone` | string, optional | One target IANA zone |
| `to_zones` | list, optional | Target IANA zones (max 8 total across both) |

At least one of `to_zone`/`to_zones` is required. Local (no network). Returns:

```json
{
  "ok": true,
  "from": {"zone": "America/Toronto", "local_time": "2027-01-04T09:00:00-05:00", "utc": "2027-01-04T14:00:00+00:00", "...": "..."},
  "to": [
    {"zone": "Europe/London", "local_time": "2027-01-04T14:00:00+00:00", "utc_offset": "+00:00", "weekday": "Monday", "day_shift": 0, "...": "..."}
  ],
  "count": 1,
  "notes": []
}
```

- `day_shift` is the target's local calendar date minus the `from` local date in
  days (e.g. `+1` when the conversion crosses midnight).
- A naive `when` inside a DST spring-forward gap returns a `ToolError`
  (`reason: nonexistent_local_time`).
- An ambiguous fall-back local time uses the earlier occurrence (`fold=0`),
  sets `from.ambiguous: true` and adds a note.
- Invalid zone names return `ToolError` (`reason: invalid_zone`); date-only
  `when` values are rejected (`reason: invalid_datetime`).

### `time_overlap`

| Argument | Type | Notes |
|---|---|---|
| `zones` | list, required | 2–6 IANA zone names |
| `date` | string, optional | UTC calendar date `YYYY-MM-DD`; default today's UTC date |

Local (no network). Intersects each zone's weekday (Mon–Fri) 09:00–17:00 local
business window with the requested UTC day (`date` is a **UTC calendar date**;
each zone's local weekday is checked). Returns:

```json
{
  "ok": true,
  "date": "2027-01-04",
  "date_basis": "UTC calendar date",
  "zones": [
    {"zone": "America/Toronto", "local_9_17": "09:00-17:00", "offset": "-05:00"},
    {"zone": "Europe/London", "local_9_17": "09:00-17:00", "offset": "+00:00"}
  ],
  "overlap_hours": [
    {
      "start_utc": "2027-01-04T14:00:00+00:00",
      "end_utc": "2027-01-04T17:00:00+00:00",
      "duration_minutes": 180,
      "local_times": {"America/Toronto": "09:00", "Europe/London": "14:00"}
    }
  ],
  "none": false
}
```

- Handles non-hour offsets (e.g. `Asia/Kolkata` +05:30) at exact minute
  precision.
- `zones[].offset` is each zone's UTC offset at 12:00 UTC on `date`.
- `none` is `true` and `overlap_hours` is `[]` when no common window exists.
- Public holidays and one-off closures are not considered.

## CLI

```bash
eva time status [--json]
eva time lookup --place PLACE [--limit N] [--json]
eva time now --zone IANA_ZONE [--json]
eva time convert --when ISO --from IANA_ZONE --to ZONE[,ZONE...] [--json]
eva time overlap --zones ZONE[,ZONE...] [--date YYYY-MM-DD] [--json]
```

`--to` and `--zones` take comma-separated lists. Errors print `✗ <message>` and
exit with status 1.

## Data sources and disclosure

- **Geocoding**: Open-Meteo Geocoding API —
  <https://geocoding-api.open-meteo.com/v1/search>, docs
  <https://open-meteo.com/en/docs/geocoding-api>. Keyless; location data is based
  on GeoNames (<https://www.geonames.org>). Open-Meteo's hosted API is free for
  non-commercial use; commercial use requires an Open-Meteo subscription/API key.
- **Timezones**: Python `zoneinfo.ZoneInfo` reading the host's IANA tz database
  (`/usr/share/zoneinfo`, `TZDATA_VERSION` reported when present). The plugin
  does not embed or invent DST rules; offsets/abbreviations come from tzdata.
- **Network**: only `https://geocoding-api.open-meteo.com` over HTTPS, stdlib
  `urllib`, descriptive User-Agent, per-request timeout (default 15 s, 5–120)
  and a 2 MiB response cap. No API key, no telemetry, no subprocesses, no files
  written. `time_now`, `time_convert` and `time_overlap` make no network calls.

### Live verification (2027-01-02)

- `GET https://geocoding-api.open-meteo.com/v1/search?name=Toronto&count=2&language=en&format=json`
  → HTTP 200 with `results`: `[{name: Toronto, latitude: 43.65333, longitude:
  -79.38389, country: Canada, country_code: CA, admin1: Ontario, timezone:
  America/Toronto, population: 2794356}, {name: Toronto, ..., timezone:
  America/New_York, country_code: US, admin1: Ohio, ...}]`.
- Unknown name (`Zzzzzqqqxyz`) and single-character name (`T`) → HTTP 200 with no
  `results` key (empty result set).
- `count=0` → HTTP 400 `{"error": true, "reason": "Parameter count must be between 1 and 100."}`.
- `zoneinfo.available_timezones()` on this host → 598 zones including
  `America/Toronto`, `UTC`, `Europe/London`, `Asia/Tokyo`; `TZDATA_VERSION` file
  present under `/usr/share/zoneinfo`.
- Checked with `zoneinfo`: `2027-01-02T12:00` is `-05:00` EST in Toronto, `+00:00`
  GMT in London, `+09:00` JST in Tokyo; 2027-03-14 02:30 Toronto is a DST gap;
  2027-11-07 01:30 Toronto is ambiguous.

## Settings

| Key | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 15 | Per-request timeout (5–120 s) |
| `default_lookup_limit` | int | 5 | Candidates returned when `time_lookup` omits `limit` (1–10) |
| `language` | str | `en` | Open-Meteo `language` parameter for place names |

Set with `eva config set --force plugins.entries.time-desk.settings.<key> <value>`.

## Tests

```bash
cd /srv/eva-agent
timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project \
  --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/time-desk/tests -q
```

Tests are fully offline: geocoding tests inject a fake fetcher or monkeypatch
`urllib.request.urlopen`; conversion and overlap tests use `zoneinfo` directly
with the host tz database.

## Platform notes

Pure Python standard library (`zoneinfo` needs Python 3.9+ and a tz database —
present on NetBSD, FreeBSD, Linux, macOS and Windows via the system or the
`tzdata` package). Runs on NetBSD, FreeBSD/Linux/macOS and Windows. If the host
has no tz database, `time_status` reports `sources.timezones.available: false`
and invalid zones return `ToolError` (`reason: invalid_zone`).
