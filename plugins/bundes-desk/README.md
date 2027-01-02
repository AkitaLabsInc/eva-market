# bundes-desk

Eva plugin `bundes-desk` — German public data from three live-verified, keyless endpoints: public holidays (feiertage-api.de), Autobahn roadworks/warnings/closures/webcams/charging (Autobahn App API), and official DWD weather warnings (`warnings.json`, JSONP wrapper stripped). Toolset `bundes-desk`, CLI `eva bundes status|holidays|autobahn|warnings`. No API keys.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `bundes_status` | — | `{ok, plugin, version, sources, coverage, tools, settings, limits, state_codes, dwd_level_legend, notes}`. No network. |
| `bundes_holidays` | `year` 2020–2035, `state?` (2-letter code) | `{year, state, state_name, scope, count, holidays, source, source_url, fetched_at, notes}`; holiday `{date, name, state, note?}` |
| `bundes_autobahn` | `road` (e.g. `A1`), `service` (`roadworks` default, `warnings`, `closures`, `webcams`, `charging`), `limit` 1–25 (10) | `{road, service, service_path, count, total, truncated, items, source, source_url, fetched_at, notes}`; item `{id, road, service, title, subtitle, description, start, end, lat, lon, is_blocked, future, display_type, ...}` |
| `bundes_warnings` | `state?` (2-letter code), `limit` 1–25 (10) | `{state, state_name, count, matched, total, truncated, warnings, issued, copyright, source, source_url, fetched_at, notes}`; warning `{state, state_short, state_code, region, event, headline, description, instruction, level, type, start, end, advance, altitude_start, altitude_end, source}` |

CLI:

```
eva bundes status [--json]
eva bundes holidays <year> [--state CODE] [--json]
eva bundes autobahn <road> [roadworks|warnings|closures|webcams|charging] [--limit N] [--json]
eva bundes warnings [--state CODE] [--limit N] [--json]
```

State codes: `BW`, `BY`, `BE`, `BB`, `HB`, `HH`, `HE`, `MV`, `NI`, `NW`, `RP`, `SL`, `SN`, `ST`, `SH`, `TH`.

## Data sources (verified live 2027-01-02)

| Source | Endpoint | What was verified live |
|---|---|---|
| feiertage-api.de | `https://feiertage-api.de/api/?jahr=2027&nur_land=BE` and `?jahr=2027` | JSON object keyed by holiday name with `{datum, hinweis}`; all 16 state codes plus `NATIONAL`. An unknown state returns `null` (HTTP 200). |
| Autobahn App API | `https://verkehr.autobahn.de/o/autobahn` | `GET /` returned the road list; `/A1/services/roadworks` (181 items), `/A1/services/warning` (5), `/A1/services/closure` (14), `/A1/services/parking_lorry`, `/A1/services/electric_charging_station` returned JSON. |
| DWD WarnWetter | `https://www.dwd.de/DWD/warnungen/warnapp/json/warnings.json` | HTTP 200 `application/json` with JSONP wrapper `warnWetter.loadWarnings({...});`; payload has `time`, `warnings`, `vorabInformation`, `copyright`. |

Honest caveats:

- **Autobahn service paths**: the live API serves warnings, closures and webcams on the **singular** paths `warning`, `closure`, `webcam`. The plural paths `warnings`, `closures`, `webcams` returned empty stubs in probes. Roadworks uses plural `roadworks`. The plugin uses the verified paths and reads the expected key defensively.
- **Autobahn webcams**: the webcam list returned empty in live probes; item fields (`imageurl`, `linkurl`, `operator`) follow the bundesAPI OpenAPI model. Image/link URLs are third-party links only and are never fetched.
- **Autobahn warnings**: warning items can include third-party traffic data (`source: "inrix"` in the payload; exposed as `data_source`). `isBlocked` arrives as a string and is converted to a boolean; `start`/`end` appear only when the API supplies `startTimestamp`/`endTimestamp`.
- **Autobahn road validation**: the road id is checked against the live `GET /` roads list; unknown roads return `not_found` (the service endpoints themselves answer 200 with empty lists for unknown roads).
- **DWD is JSONP, not clean JSON**: the plugin strips the `warnWetter.loadWarnings(...);` wrapper before parsing, and marks the source `format: "jsonp"` in status. It is not scraping HTML. DWD short codes `NS`, `NRW`, `SA` are mapped to `NI`, `NW`, `ST`.
- **feiertage-api.de** is a free community service (also for commercial use) built from Wikipedia's German holiday table — convenient, not an official government API. Others (e.g. bund.dev APIs, bills portals) are link-only and not implemented.

## Settings

| Setting | Type | Default | Notes |
|---|---|---|---|
| `timeout_seconds` | int | 20 | Per-request timeout, 1–60. |

Set with `eva config set --force plugins.entries.bundes-desk.settings.timeout_seconds 20`.

## Disclosure and safety

- Network targets are fixed HTTPS URLs only: `feiertage-api.de`, `verkehr.autobahn.de`, `www.dwd.de`. No user-supplied URLs are fetched; no HTML scraping.
- Production HTTP is stdlib `urllib` only: HTTPS enforced, no credentials in URLs, no redirects, timeout, 4 MB body cap, `urlencode` for parameters, descriptive User-Agent.
- Autobahn responses can be ~300 KB (A1 roadworks); only the requested `limit` (≤ 25) items are returned, with `total`/`truncated` disclosed.
- No cache, telemetry, subprocesses, extra dependencies or disk writes. No API keys.
- Attribution: Autobahn data © Autobahn GmbH des Bundes (Autobahn App API); DWD warnings © Deutscher Wetterdienst (`copyright` field in the payload), check DWD terms; feiertage-api.de holiday data is derived from Wikipedia (free service, no official status). DWD warnings are informational, not a safety guarantee.

## Tests

Offline (fake fetcher; no network):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/parliament-desk/tests /srv/eva-market/plugins/bundes-desk/tests -q
```

## Platform

Pure Python stdlib + the Eva SDK; works on NetBSD, FreeBSD, Linux, macOS and Windows.
