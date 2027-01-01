# Weather Alerts for Eva

Official keyless severe-weather alerts from the **US National Weather Service** and
**Environment and Climate Change Canada**, as three native Eva tools:

- active alerts for a US state/territory/marine area code (`NY`) or Canadian
  province/territory code (`ON`)
- full detail for one alert by id
- alerts covering a latitude and longitude

No API key, account, cookie or configuration is needed. Every call fetches live data; the
plugin writes no files, keeps no cache and runs nothing in the background.

## Install

```bash
eva plugins install weather-alerts --enable
```

Or copy this directory into your Eva home's `plugins/` folder and run
`eva plugins enable weather-alerts`. Start a new session after installing so the tools
appear. The tools are in the `weather-alerts` toolset.

## Tools (`weather-alerts` toolset)

| Tool | Arguments | Returns |
|---|---|---|
| `alerts_active` | `area` (two-letter code), optional `severity` (`extreme`, `severe`, `moderate`, `minor`, `unknown`, or a comma list like `severe,extreme`), optional `limit` (1-100, default 20) | Envelope with `source`, `area`, `severity_filter`, `fetched_at`, `updated`, `total`, `count`, `excluded_inactive`, `alerts` and `notes` |
| `alert_detail` | `id` — an id returned by the other tools, a `detail_url`, or `nws:<id>` / `eccc:<id>` | `{fetched_at, alert, notes}` with the full untruncated record, plus `instruction` (NWS) and `risk_colour` (ECCC) |
| `alerts_for_point` | `lat` (-90..90), `lon` (-180..180) | Envelope with `latitude`, `longitude`, `fetched_at`, `sources_queried`, `count`, `alerts`, `errors` and `notes` |

### Area codes

US codes (NWS): state/territory codes `AL AK AS AR AZ CA CO CT DE DC FL GA GU HI ID IL IN
IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA PR RI SC SD TN TX
UT VT VI VA WA WV WI WY MP PW FM MH`, and NWS marine codes `AM AN GM LC LE LH LM LO LS PH
PK PM PS PZ SL`.

Canadian codes (ECCC): `AB BC MB NB NL NS NT NU ON PE QC SK YT`.

The two sets are disjoint, so one code identifies both the area and its feed. Area codes
are validated locally before any request; an unknown code returns an `invalid_arguments`
tool error.

### Alert records

`alerts_active` and `alerts_for_point` return **summaries**; `alert_detail` returns the
full record. Common fields (null where the source has no equivalent):

| Field | Meaning |
|---|---|
| `id` | NWS alert identifier (`urn:oid:...`) or ECCC feature id; pass it to `alert_detail` |
| `source` | `nws` or `eccc` |
| `event` | NWS `event` or ECCC `alert_name_en` |
| `headline` | NWS `headline`; for ECCC the composed `"<alert_name_en>: <feature_name_en>"` |
| `severity` | Normalized `extreme`, `severe`, `moderate`, `minor` or `unknown` |
| `severity_basis` | `feed` (NWS publishes CAP severity) or `derived` (ECCC; see below) |
| `urgency`, `certainty` | Lower-cased NWS CAP values; null for ECCC |
| `status` | NWS `status` lower-cased (`actual`, `test`, ...) or ECCC `status_en` (`issued`, `continued`, `ended`) |
| `alert_type`, `alert_code` | ECCC `alert_type` (`warning`, `statement`, ...) and code (`SPS`, `SFW`, ...); for NWS, `alert_code` is the NWS/SAME event code |
| `area` | NWS `areaDesc` or ECCC `feature_name_en` |
| `province` | ECCC `province`; null for NWS |
| `sent`, `effective`, `onset`, `expires`, `ends` | Source timestamps, kept exactly as published (ISO 8601 with the feed's offset); ECCC maps `publication_datetime`, `validity_datetime`, `expiration_datetime` and `event_end_datetime`; `onset` is null for ECCC |
| `description` | NWS `description` or ECCC `alert_text_en`; summaries keep the first 400 characters and set `description_truncated: true`; `alert_detail` returns the full text with `description_truncated: false` |
| `detail_url` | Canonical API URL of the alert |

`alert_detail` adds `instruction` (NWS `instruction`; null for ECCC) and `risk_colour`
(ECCC `risk_colour_en`; null for NWS).

Alerts are sorted by severity (extreme first) and then newest `sent` first. `total` in
`alerts_active` is the number matching the area and severity filter before `limit`;
`count` is the number returned.

### What is excluded from active listings

- **NWS:** entries whose `status` is not `actual` (test, draft, exercise, system) are
  left out of `alerts_active` and `alerts_for_point`; they are counted in
  `excluded_inactive` and mentioned in `notes`.
- **ECCC:** entries with `status_en: "ended"` (or French `terminé`) are left out the
  same way; active ECCC statuses are `issued` and `continued`.

`alert_detail` still returns any of these by id and notes the status.

### ECCC severity is derived

ECCC's GeoJSON collection publishes `alert_type` but no CAP `severity`. To make severity
filtering work across both countries, the plugin derives:

| ECCC `alert_type` | Normalized `severity` |
|---|---|
| `warning` | `severe` |
| `watch` | `moderate` |
| `advisory`, `statement` | `minor` |
| anything else | `unknown` |

The raw `alert_type` and `alert_code` are always returned, and `severity_basis` is
`derived` for every ECCC alert. Treat it as a convenience for filtering, not as an
official ECCC severity rating.

## Data sources and disclosure

- **United States — NWS:** `https://api.weather.gov/alerts/active?area=CODE` (active by
  area), `https://api.weather.gov/alerts/active?point=LAT,LON` (active by point) and
  `https://api.weather.gov/alerts/{id}` (detail). The NWS alert feed covers the United
  States and its marine areas; for points outside them NWS returns HTTP 400, which
  `alerts_for_point` reports as "outside NWS coverage" rather than an error. Requests
  carry a `User-Agent` header naming this plugin
  (`EvaWeatherAlerts/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)`) as
  NWS requires, plus a JSON `Accept` header.
- **Canada — ECCC:** `https://api.weather.gc.ca/collections/weather-alerts/items` with
  `province=CODE` (active by province), `bbox=minlon,minlat,maxlon,maxlat` (candidate
  alerts around a point, then refined locally by point-in-polygon) and
  `.../items/{id}?f=json` (detail). The collection is the OGC API Features GeoJSON feed
  published by Environment and Climate Change Canada.
- **What is sent:** only the requested area code, coordinates or alert id. No API key,
  account, cookie, credential or personal data is used. HTTPS only, host-allowlisted,
  no redirects followed, response size capped and requests time out after 20 seconds.
  HTTP goes through Eva's policy-checked `services.http.request`; the stdlib fallback
  refuses non-public addresses.
- **What is stored:** nothing. No files, cache, database, settings or environment
  variables. Nothing runs in the background, polls or self-updates.
- **Coverage:** these two feeds cover the United States (and US marine areas) and Canada
  only. Other countries have no data here.

## Limits and safety

- These are **public feeds that can lag, omit updates, be rate-limited or go down**.
  Every result carries `fetched_at` and `alerts_active` also carries the feed's own
  `updated` where the source publishes one. When a feed fails the tool returns an error
  (or, for `alerts_for_point`, records it in `errors` when the other feed answered); it
  never serves stale data.
- ECCC bbox candidates come from a 0.25-degree box around the point and are then filtered
  locally by the published polygon (holes respected). A point just outside a polygon
  boundary can be excluded; treat results as advisory.
- ECCC French fields (`*_fr`) are not returned; fields are the English ones.
- **This is not official advice.** It is a convenience view of public feeds. For
  life-safety decisions, follow local emergency officials, official alerts and
  authorities. No provider endorsement is implied.

## Develop

Run the offline test suite from the Eva checkout (no network is used; HTTP is faked in
memory):

```bash
cd /srv/eva-agent
uv run --with pytest --with pydantic --no-project python -m pytest /srv/eva-market/plugins/weather-alerts/tests -q
```

Each fixture in `tests/fixtures/` is a real feed response shape captured on 2027-01-01;
see `tests/fixtures/README.md` for the URL and any trimming.

Validate the package:

```bash
eva plugins manifest /srv/eva-market/plugins/weather-alerts
eva plugins manifest /srv/eva-market/plugins/weather-alerts --check
eva plugins validate /srv/eva-market/plugins/weather-alerts --require-sdk
eva plugins doctor /srv/eva-market/plugins/weather-alerts
```

## License

MIT, see [LICENSE](LICENSE). Copyright © 2026 Akita Labs. The licence covers this code,
not the upstream weather data.
