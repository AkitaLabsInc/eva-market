# storm-belt

Eva plugin `storm-belt` — NOAA/NHC tropical cyclone monitoring from keyless public feeds.
Five tools (`storm_status`, `storm_active`, `storm_track`, `storm_outlook`, `storm_alerts`)
and a CLI: `eva storm status|active|track|outlook|alerts` (all support `--json`).

Informational only. For life-safety decisions follow NHC advisories and local emergency
officials. General NWS/ECCC/USGS hazards remain in `hazard-watch`.

## Tools

| Tool | What it returns |
| --- | --- |
| `storm_status` | Feed list, active count (per basin), data freshness (`checked_at`, `latest_storm_update`, GIS RSS `pubDate`), official season windows and a season note. Fetches CurrentStorms.json plus the Atlantic GIS RSS feed (best-effort; a GIS failure is recorded in `errors`). |
| `storm_active` | Active storms normalized from NHC CurrentStorms.json: `id`, `name`, `basin`, `classification`, `classification_name`, `intensity_kt`, `pressure_mb`, `movement` (`direction_deg`, `direction`, `speed_mph`, `text`), `position` (`lat`, `lon`, `label`), `advisory_time`, advisory/discussion/graphics links, `forecast_track`, `track_cone`. Optional `basin`: `atlantic`, `east_pacific`, `central_pacific`. |
| `storm_track` | For an active storm (`storm` = id or name): forecast points parsed from NHC's forecast-track KMZ — `hour`, `valid_at` (NHC's local-time label, as printed), `lat`, `lon`, `max_wind_kt`, `wind_gust_kt` — plus advisory info, cone/zip/KMZ links, metadata and disclosure. If CurrentStorms lists no KMZ it returns `track_available: false` with links instead of inventing coordinates. |
| `storm_outlook` | Official NHC Tropical Weather Outlook text (`basin`: `atlantic` default, `east_pacific`, `central_pacific`), with WMO header, AWIPS id, headline, issuance line/date and an `off_season` flag. |
| `storm_alerts` | US NWS active alerts filtered client-side to Hurricane, Tropical Storm and Storm Surge Watches/Warnings, queried by `state` (2-letter code) or `lat`+`lon`. Normalized `{id, event, severity, headline, area, issued, expires, url}`. |

A ToolError is returned for network/HTTP failures, malformed upstream payloads, unknown
storms and invalid arguments; handlers never raise.

## Sources and live verification (2027-01-02, off-season)

All production requests are stdlib `urllib` HTTPS GETs with a 15 s default timeout and
`User-Agent: EvaStormBelt/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)`.
No API key. No URL from tool arguments; `state`/`point` are encoded with `urlencode`.

Verified live on 2027-01-02:

- **NHC CurrentStorms JSON** — `https://www.nhc.noaa.gov/CurrentStorms.json` returned HTTP
  200 `{"activeStorms": []}` (24 bytes; Last-Modified 12 Nov 2026). The entry shape was
  verified against NHC's official *Tropical Cyclone Status JSON File Reference* and NHC's
  archived snapshot
  `https://www.nhc.noaa.gov/archive/activeJson/2026/CurrentStorms_2026-10-23-0924.json`
  (EP222026 Vance). Current files encode `intensity`/`pressure` as strings and use
  `latitudeNumeric`/`longitudeNumeric`; the normalizer accepts both those and the
  documented numeric/snake_case variants. `movementSpeed` is miles per hour, as
  documented by NHC.
- **NHC GIS RSS** — `https://www.nhc.noaa.gov/gis-at.xml` (also `gis-ep.xml`,
  `gis-cp.xml`) returned HTTP 200 XML; channel `pubDate` was
  `Sat, 02 Jan 2027 05:40:08 GMT` and the only item was the season note
  ("The Atlantic hurricane season runs from June 1st through November 30th.").
- **NHC Tropical Weather Outlook text** — fixed pages
  `https://www.nhc.noaa.gov/text/MIATWOAT.shtml` (Atlantic, live Special Tropical
  Weather Outlook issued `1005 AM EST Mon Dec 28 2026` discussing AL95),
  `MIATWOEP.shtml` (Eastern Pacific, last scheduled outlook `1000 PM PST Mon Nov 30
  2026`) and `HFOTWOCP.shtml` (Central Pacific, last scheduled outlook `800 PM HST Mon
  Nov 30 2026`). Each page wraps the NWS text product in a `<pre>` block; the plugin
  extracts that block, drops the page language link, and parses only header fields
  (it does not rewrite the product text). Plain `.txt` variants returned 404 and are
  not used.
- **NHC forecast track KMZ** — `forecastTrack.kmzFile` from CurrentStorms. Live off-season
  had no active storms, so the flow was verified with NHC's archived EP222026 advisory 8
  KMZ (`https://www.nhc.noaa.gov/storm_graphics/api/EP222026_008adv_TRACK.kmz`, HTTP 200
  `application/vnd.google-earth.kmz`, 8 KB). It contained one KML with 11 placemarks:
  initial point + 12/24/36/48/60/72/96/120-hour forecast Point placemarks (coordinates,
  "N hr Forecast", "Valid at", "Maximum Wind", "Wind Gusts") and 72/120-hour LineStrings.
  The plugin parses the Point placemarks only. KMZ URLs supplied by CurrentStorms are
  accepted only when `https` on `www.nhc.noaa.gov`, `nhc.noaa.gov`,
  `www.hurricanes.gov` or `hurricanes.gov`; anything else is rejected before any fetch.
- **NWS active alerts** — `https://api.weather.gov/alerts/active?event=<event>` returned
  HTTP 200 empty FeatureCollections for Tropical Storm Warning, Hurricane Warning,
  Hurricane Watch, Tropical Storm Watch, Storm Surge Warning and Tropical Cyclone
  Statement. The `area` + `event` combination and point queries were verified live with
  non-tropical events (`area=FL&event=Flood Warning` → 21 features; `?area=FL` → 23
  features, 3 non-tropical), confirming the one-request `area=`/`point=` query and
  client-side filtering used by `storm_alerts`.

Not verified / not implemented:

- No live named storm existed on 2027-01-02, so `storm_active`, `storm_track` (live
  storm resolution), `storm_alerts` (live tropical hits) and the in-season branches
  were exercised with offline fixtures built from the verified shapes, not a live
  cyclone.
- GIS shapefile ZIP archives (`.zip`) are not parsed; the KMZ is the verified
  machine-readable track source. `zip_url` is exposed as a link only.
- No historical/best-track lookup, no NHC RSS advisory text parsing, no non-US alert
  agencies, no marine-only forecast products, no caching or background polling.

## Coverage and caveats

- Official NHC season windows: Atlantic Jun 1–Nov 30; Eastern Pacific May 15–Nov 30;
  Central Pacific Jun 1–Nov 30. Outside them an empty CurrentStorms list is normal,
  but NHC may still issue Special Tropical Weather Outlooks and off-season cyclones can
  occur. Off-season outlook pages often show the last scheduled product — always read
  `issued_text`.
- `storm_track` coordinates come from NHC's public KML placemark descriptions and Point
  geometry, not the authoritative GIS shapefiles. `valid_at` is printed local time and
  is not converted to UTC. If the KMZ is missing, contains no point placemarks or fails
  validation, the tool says so and does not fabricate a track.
- NWS alerts are US-only (states, territories, coastal waters) and are filtered
  client-side from active alerts; general hazards are covered by `hazard-watch`.
- No telemetry, subprocesses, files, cache or API keys. Settings are read from plugin
  configuration.

## Settings

- `request_timeout_seconds` (default 15, 1–120) — per-request timeout.
- `max_results` (default 50, 1–200) — maximum NWS alerts returned.

## CLI

```
eva storm status [--json]
eva storm active [--basin atlantic|east_pacific|central_pacific] [--json]
eva storm track --storm ID_OR_NAME [--json]
eva storm outlook [--basin atlantic|east_pacific|central_pacific] [--json]
eva storm alerts (--state XX | --lat LAT --lon LON) [--json]
```

CLI errors return exit code 1 with a `✗ …` message.

## Tests

Offline (fake fetcher and monkeypatched `urllib.request.urlopen`):

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/storm-belt/tests -q
```

## Licence and attribution

Plugin code MIT (Akita Labs). NOAA/NHC and NWS data are US Government public data;
NHC and NWS names and marks belong to NOAA. No government logos are bundled. Data are
provided as-is, may lag or be unavailable, and are not official safety advice.
