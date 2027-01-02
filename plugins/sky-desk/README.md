# sky-desk

Eva plugin `sky-desk` — sun, moon and ISS sky data from keyless public sources (toolset `sky-desk`). See `plugin.yaml` for the full manifest.

## Tools

| Tool | What it does |
| --- | --- |
| `sky_status` | Offline status: sources, fallbacks, timeout, endpoints, limits and caveats. No network call. |
| `sky_sun` | Sunrise/sunset, solar noon, civil twilight and day length for `lat`, `lon`, optional `date` (YYYY-MM-DD, default today UTC) and `timezone` (fixed UTC offset hours, default 0). USNO primary; sunrise-sunset.org fallback. |
| `sky_moon` | Moon phase for a date (at 12:00 UTC) with `phase_name`, `illumination_percent`, `age_days`, `next_new` and `next_full`. USNO primary moon phases; local mean-lunation fallback. |
| `sky_iss` | Current ISS sub-satellite position (`lat`, `lon`, `timestamp`) from Open Notify over an explicit keyless HTTP allowlist; HTTPS fallback wheretheiss.at adds `altitude_km`, `velocity_kmh` and sunlit `visibility`. |

All times are UTC ISO-8601 (`*_utc`); `*_local` fields use the fixed offset supplied.

## CLI

```text
eva sky status [--json]
eva sky sun LAT LON [--date YYYY-MM-DD] [--timezone HOURS] [--json]
eva sky moon [--date YYYY-MM-DD] [--json]
eva sky iss [--json]
```

`eva sky` did not collide with any core command or other plugin CLI root (checked 2027-01-02). If a future plugin claims `sky`, the same commands can be registered under `sky-desk`. CLI failures print `✗ …` and exit 1.

## Sources (verified live 2027-01-02)

### Sun

- **Primary:** USNO Astronomical Applications Department, *Complete Sun and Moon Data for One Day* — `GET https://aa.usno.navy.mil/api/rstt/oneday?date=YYYY-MM-DD&coords=lat,lon&tz=0`. The live response is GeoJSON whose `properties.data` is an **object** (not the text table older docs suggest) containing `sundata: [{phen, time}]`, `moondata`, `curphase` and `fracillum`. Polar day/night appear as `"Object continuously above/below the Horizon"` entries with `time: null` and no Rise/Set. Invalid input returns HTTP 400 `{"error": "…"}`; dates are limited to 1700–2100; `tz` is east-positive local time minus UT1 (-12..+14). USNO times have **minute** precision.
- **Fallback:** sunrise-sunset.org — `GET https://api.sunrise-sunset.org/json?lat=&lng=&date=&formatted=0`. Returns `{results:{sunrise, sunset, solar_noon, day_length, civil_twilight_begin, civil_twilight_end}, status:"OK", tzid:"UTC"}` (second precision). On polar day/night it still returns `status: "OK"` but with `1970-01-01T00:00:00/01+00:00` placeholder timestamps and `day_length: 0`; these are normalised to `null`, and the polar state is inferred from an approximate solar declination.

The plugin requests USNO with `tz=0` and derives local times from the fixed offset, so `date` is always the UTC calendar date of the computation.

### Moon

- **Primary:** USNO *Dates of Primary Phases of the Moon* — `GET https://aa.usno.navy.mil/api/moon/phases/date?date=YYYY-MM-DD&nump=12` (nump 1–99). Returns `{phasedata: [{phase, year, month, day, time}], numphases, year}` with phase times in **Universal Time**, minute precision. The plugin looks back 40 days and takes the bracketing new moons plus the neighbouring full moon.
- **Computed locally:** `phase_name`, `age_days` and `illumination_percent` are evaluated for 12:00 UTC on the requested date. The phase angle is interpolated between the bracketing USNO primary phases (new = 0°, first quarter = 90°, full = 180°, last quarter = 270°), and illumination uses `(1 - cos(angle)) / 2` (verified 2027-01-02: 2027-01-02 gives 24.8% vs USNO's 24% `fracillum`). `phase_name` uses USNO `curphase`-style thresholds — New Moon at ~0% illuminated, Full Moon at ~100%, First/Last Quarter at ~50%, otherwise waxing/waning crescent or gibbous — so 2027-01-08 is "New Moon" (0%) and 2027-01-09 is "Waxing Crescent" (2%), matching USNO's one-day `curphase` wording.
- **Fallback:** if USNO fails, a mean synodic month (29.530588853 days) from the 2000-01-06 18:14 UTC reference new moon is used and `source` becomes `local_approximation` (phase times can be off by roughly half a day to a day).

### ISS

- **Primary:** Open Notify `http://api.open-notify.org/iss-now.json` — `{iss_position:{latitude,longitude}, timestamp, message:"success"}`. **Open Notify's HTTPS endpoint (`https://api.open-notify.org/iss-now.json`) was unreachable when verified 2027-01-02 (connection refused)**, so this one exact keyless URL is explicitly allowlisted over plain HTTP (`allow_http_iss`, default true). No other HTTP URL is accepted. Set `allow_http_iss: false` to require HTTPS.
- **Fallback / HTTPS mode:** wheretheiss.at `https://api.wheretheiss.at/v1/satellites/25544` — `{latitude, longitude, altitude, velocity, visibility, timestamp, units:"kilometers"}` (HTTPS; responses took a few seconds when verified, so keep requests to about one per second at most). `visibility` is the satellite's sunlit state (`daylight`/`eclipsed`), not ground visibility.
- **Not used:** `http://api.open-notify.org/astros.json` returned HTTP 200 but its crew list was stale (still listing 2024 crews) on 2027-01-02, so no people-in-space data is exposed.

## Settings

- `request_timeout_seconds` — 1–60 (default 15).
- `allow_http_iss` — bool, default `true`. Allows the explicitly allowlisted keyless HTTP Open Notify `iss-now.json` endpoint as the primary ISS source. Set `false` to skip it and use wheretheiss.at over HTTPS.

No API keys are needed. No cache, telemetry, subprocesses or extra dependencies; production uses only the standard library `urllib`.

## Caveats

- **Rise/set are approximate.** USNO defines sunrise/sunset as the upper edge of the Sun's disk on the horizon with average atmospheric refraction, an observer at sea level on level terrain. Elevation, terrain, weather and unusual refraction can shift actual times by minutes.
- **Polar day/night:** `sunrise_utc`/`sunset_utc` are `null`, `polar_day` or `polar_night` is `true`, and `day_length_minutes` is 1440 or 0. The fallback infers the polar state approximately when it sees placeholder timestamps.
- **Fixed offsets only.** `timezone` is a fixed number of hours from UTC; DST rules are not applied. Because the computation uses the UTC date, local times may fall on the adjacent calendar day.
- **Moon values are approximations.** Illumination can differ from USNO's `fracillum` by a few percentage points; primary-phase times are only as precise as USNO's minute values. The local fallback is coarser.
- **ISS positions go stale immediately.** The ISS moves about 7.7 km/s; the tool reports the source timestamp and is not a pass or visibility prediction.
- No published numeric rate limits were found for these public endpoints. Requests are made per tool call; keep volume modest.

## Tests

```sh
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/sky-desk/tests -q
```

Tests are offline: store tests inject a fake fetcher, and end-to-end/CLI tests monkeypatch `urllib.request.urlopen`.
