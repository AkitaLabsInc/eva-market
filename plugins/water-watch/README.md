# Water Watch

Keyless water levels, streamflow and marine observations for Eva, from public
HTTPS sources with the Python standard library only (`urllib` + `json`). No
API keys, no telemetry, no subprocesses, no files.

- **Plugin name:** `water-watch`
- **Tools (toolset `water-watch`):** `water_status`, `water_gauge`, `water_nearby`, `water_marine`
- **CLI:** `eva water status | gauge | nearby | marine`
- **Platforms:** any OS with Python 3.10+ (NetBSD, FreeBSD, Linux, macOS, Windows)

## Install

```bash
eva plugins install water-watch --enable     # once published in the Eva Market catalog
# or from a checkout of eva-market:
eva plugins validate /srv/eva-market/plugins/water-watch --require-sdk
```

## Settings

| Setting | Type | Default | Notes |
|---|---|---|---|
| `request_timeout_seconds` | `int` | `15` | Per-request timeout, clamped to 5–60 s. |

No API keys are needed. Nothing is stored.

## Sources and live verification (checked 2027-01-02)

### USGS Water Services (NWIS)

- Instantaneous values: `https://waterservices.usgs.gov/nwis/iv/?format=json&sites=<id>&parameterCd=<codes>&siteStatus=all`
- Site metadata / nearby lookup: `https://waterservices.usgs.gov/nwis/site/?format=rdb&...`
- **Verified live 2027-01-02:** HTTP 200 for site `01646500` (Potomac River near
  Washington DC): `00060` = 25500 ft³/s, `00065` = 5.35 ft; multi-site queries
  and the RDB site service also returned HTTP 200.
- Common parameter codes:

| Code | Normalized `parameter` | Unit in response |
|---|---|---|
| `00060` | `discharge` | `ft3/s` (cfs) |
| `00065` | `gage_height` | `ft` |
| `00010` | `water_temperature` | `degC` |
| `00300` | `dissolved_oxygen` | `mg/L` |
| `63680` | `turbidity` | `FNU` |
| `00045` | `precipitation` | `in` |

  The unit always comes from the response (`variable.unit.unitCode`); unknown
  codes are normalized as `param_<code>`. Values are provisional and may be
  revised.
- `params` accepts parameter codes or names (`discharge`, `gage_height`,
  `flow`, `water_temperature`, …); default is `00060,00065`.

### ECCC MSC GeoMet OGC API (Canada)

- Real-time: `https://api.weather.gc.ca/collections/hydrometric-realtime/items?f=json&STATION_NUMBER=<id>&sortby=-DATETIME&limit=1`
  — `LEVEL` (m), `DISCHARGE` (m³/s), `DATETIME` (UTC).
- Stations: `https://api.weather.gc.ca/collections/hydrometric-stations/items?f=json&bbox=...&limit=100`
  — `STATION_NUMBER`, `STATION_NAME`, `REAL_TIME` (0/1), `STATUS_EN`.
- Daily means: `https://api.weather.gc.ca/collections/hydrometric-daily-mean/items?f=json&STATION_NUMBER=<id>&sortby=-DATE&limit=1`
  — historical, often lagging by months/years; used **only** as a fallback and
  labelled `data_kind: "daily_mean"` with a lag note.
- **Checked 2027-01-02:** collection shapes, field names and `sortby=-DATETIME`
  / `sortby=-DATE` were verified from MSC GeoMet documentation and endpoint
  responses. **Direct HTTPS from this host to `api.weather.gc.ca` timed out at
  TCP connect** (all ECCC hosts in 205.189.10.0/24), so calls return an honest
  `unreachable` ToolError on this host until the network path is available.
- `params` accepts Canada fields `level` / `discharge` (also aliases
  `water_level`, `gage_height`, `00065`, `00060`); default is both. Normalized
  `parameter` names: `water_level` (m) and `discharge` (m³/s). `*_SYMBOL_EN`
  strings, when present, are returned as `qualifiers`.

### NOAA NDBC

- **Verified live 2027-01-02:** `https://www.ndbc.noaa.gov/data/realtime2/44025.txt`
  and `41009.txt` returned HTTP 200 fixed-width 18-column tables.
- `https://www.ndbc.noaa.gov/data/latest_obs/<station>.txt` returned a short
  **human-readable summary** (e.g. `Seas: 4.6 ft`, `Water Temp: 51.4 °F`), not
  fixed-width, so the tool parses `realtime2/<station>.txt` instead.
- Columns: `YY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES ATMP WTMP DEWP
  VIS PTDY TIDE`. `WSPD`/`GST` are m/s and converted to knots
  (× 1.9438444924406); `WVHT` m; `DPD` s; `PRES` hPa; `ATMP`/`WTMP` °C. `MM`
  means missing and the field is omitted. Observations are **not
  quality-controlled**. The latest row (first data row) is returned.

## Tools

All handlers return a dict or a `ToolError` with `{"reason": ...}`; they never
raise.

### `water_status`

No network. Returns verified sources with endpoints and verification notes,
USGS parameter codes, units, limits (`radius_km <= 100`, `limit <= 15`, timeout,
response cap, ECCC request caps), `ndbc_format_note` and `caveats`.

### `water_gauge`

| Argument | Type | Notes |
|---|---|---|
| `source` | `"usgs"` \| `"canada"` | Required |
| `site_id` | `str` | USGS site number (`01646500`) or ECCC station number (`02GA016`); case-insensitive for Canada |
| `params` | list or comma string, optional | USGS codes/names (default `00060,00065`) or Canada fields `level`/`discharge` (default both) |

Returns a normalized gauge:

```json
{
  "source": "usgs",
  "site_id": "01646500",
  "name": "POTOMAC RIVER NEAR WASH, DC LITTLE FALLS PUMP STA",
  "lat": 38.94977778,
  "lon": -77.12763889,
  "observed_at": "2027-01-02T14:50:00Z",
  "values": [
    {"parameter": "discharge", "value": 25500, "unit": "ft3/s", "qualifiers": ["P"]},
    {"parameter": "gage_height", "value": 5.35, "unit": "ft", "qualifiers": ["P"]}
  ],
  "url": "https://waterservices.usgs.gov/nwis/iv/?format=json&sites=01646500&parameterCd=00060,00065&siteStatus=all"
}
```

- `observed_at` is UTC ISO-8601; for ECCC daily-mean fallback it is the daily
  `DATE` (`YYYY-MM-DD`).
- Optional fields (`name`, `lat`, `lon`, `observed_at`, `qualifiers`) are
  omitted when unavailable. `values` is always a list.
- ECCC results add `data_kind`: `realtime`, `daily_mean`, or `metadata_only`.
  `daily_mean` and `metadata_only` include a `note`.
- If USGS returns no instantaneous series for a site, the site service is
  checked: a known site returns `values: []` with a note; an unknown site is a
  `not_found` ToolError. ECCC falls back realtime → daily mean → station
  metadata → `not_found`.

### `water_nearby`

| Argument | Type | Notes |
|---|---|---|
| `lat`, `lon` | numbers | Required; `-90..90`, `-180..180` |
| `radius_km` | float | `0 < radius_km <= 100`, default `25` |
| `source` | `"usgs"` \| `"canada"` \| `"both"` | Default `both` |
| `limit` | int | `1..15`, default `10` |
| `params` | optional | Same as `water_gauge` |

A lat/lon radius is converted to a bbox (`lat ± radius/111.32`,
`lon ± radius/(111.32·cos(lat))`, clamped at poles/±180). Results are sorted
nearest-first and capped at `limit`. Envelope:

```json
{
  "ok": true, "lat": 38.94, "lon": -77.12, "radius_km": 10.0, "source": "both",
  "bbox": [-77.2355, 38.8502, -77.0045, 39.0298],
  "count": 2, "total_before_limit": 2,
  "gauges": [{"source": "usgs", "site_id": "...", "name": "...", "lat": ..., "lon": ...,
              "distance_km": 1.2, "observed_at": "...", "values": [...], "url": "..."}],
  "sources_succeeded": ["usgs"], "errors": []
}
```

- USGS: one RDB site-service bbox request (active sites with instantaneous
  data), distance filter, then a single multi-site NWIS iv request for the
  nearest `limit` sites.
- ECCC: one stations bbox request (up to 100 rows, real-time stations
  preferred), then one real-time detail request per selected station (at most
  `limit` and at most 15). A station detail failure becomes a `note` on that
  gauge instead of failing the list.
- If one source fails the other still returns and the failure is listed in
  `errors`; if every requested source fails, the handler returns a `ToolError`.

### `water_marine`

| Argument | Type | Notes |
|---|---|---|
| `station_id` | `str` | NOAA NDBC 5-character id (`44025`, `41009`); case-insensitive |

Returns:

```json
{
  "station": "41009",
  "time_utc": "2027-01-02T15:30:00Z",
  "wind_dir_deg": 330,
  "wind_speed_kt": 13.6,
  "gust_kt": 15.6,
  "wave_height_m": 1.6,
  "dominant_period_s": 12,
  "pressure_hpa": 1022.4,
  "air_temp_c": 18.5,
  "source_url": "https://www.ndbc.noaa.gov/data/realtime2/41009.txt"
}
```

Fields with `MM` (missing) are omitted (`water_temp_c` is `MM` for this
example, so it is absent); `station`, `time_utc` and `source_url` are always
present. If every measurement is missing, a `note` is included.

## CLI

```bash
eva water status [--json]
eva water gauge --source usgs 01646500 [--params 00060,00065] [--json]
eva water gauge --source canada 02GA016 [--params level,discharge] [--json]
eva water nearby --lat 38.94 --lon -77.12 [--radius-km 25] [--source both] [--limit 10] [--json]
eva water marine 44025 [--json]
```

Errors print `✗ …` and exit 1.

## Caveats and safety

- **Provisional data.** USGS instantaneous values are provisional and may be
  revised or discontinued. ECCC real-time values may lag or contain symbols;
  daily means are historical and can lag by months or years. NDBC observations
  are not quality-controlled.
- **Official warnings prevail.** This plugin reports raw observations only. It
  is not a flood warning, navigation or safety service. For floods, storm
  surge, marine warnings, evacuation or boating decisions, check the relevant
  official agency (NWS/NOAA, ECCC/Wateroffice, USGS/state agencies, Coast
  Guard) and follow their instructions.
- **Report the observation time.** Always include `observed_at`/`time_utc` and
  units when summarizing; a stale reading is not current conditions.
- **Network scope.** HTTPS only, to four allowlisted public hosts, URLs built
  from validated ids/numbers/bboxes; 2 MiB response cap; 5–60 s timeout. No
  arbitrary URLs, no redirects to other logic, no keys, no personal data.
- **ECCC reachability.** On this host `api.weather.gc.ca` timed out at TCP
  connect on 2027-01-02; ECCC tools therefore return an `unreachable` ToolError
  here. The collection shapes are implemented from verified MSC GeoMet
  documentation and endpoint responses; retry from a network that can reach
  ECCC.

## Tests

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/water-watch/tests -q
```

Offline only: a fake fetcher replaces transport (plus a monkeypatched
`urllib.request.urlopen` for the default transport path). Coverage includes
status, bbox/haversine math, RDB parsing, USGS single/multi-site gauges, ECCC
real-time/daily/metadata fallbacks and errors, nearby merging/limits/request
caps, NDBC fixed-width parsing and knot conversion, ToolError boundaries and
CLI exit codes.

## Files

- `plugin.yaml` — manifest (`manifest_version: 2`)
- `__init__.py` — tool registration (`water_status`, `water_gauge`, `water_nearby`, `water_marine`)
- `store.py` — settings, HTTP transport, parsers, source clients, normalization
- `tools.py` — `ToolParams` and handlers returning dicts / `ToolError`
- `cli.py` — `eva water …` commands
- `tests/` — offline test suite

MIT © Akita Labs. See `LICENSE`.
