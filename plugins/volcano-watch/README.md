# Volcano Watch

Eva plugin `volcano-watch` — USGS Volcano Hazards Program alert status from the keyless HANS public API. Four tools (`volcano_status`, `volcano_elevated`, `volcano_list`, `volcano_detail`) and the `eva volcano` CLI.

Informational only. Alert levels and aviation color codes are official USGS values, but interim updates may lag; for eruptions follow the official observatory. **Not for aviation decisions.**

## Install

From Eva Market (once the catalog entry is published):

```bash
eva plugins install volcano-watch --enable
```

For a local checkout, copy the plugin directory into `$HERMES_HOME/plugins/volcano-watch` (without `tests/` and `__pycache__`) and enable it with `eva plugins enable volcano-watch`.

## Tools (toolset `volcano-watch`)

| Tool | Arguments | Returns |
|---|---|---|
| `volcano_status` | none | Offline source metadata: HANS base/docs URLs, verified endpoints, coverage, alert/color vocabularies, limits and caveats. No network call. |
| `volcano_elevated` | none | `{ok, fetched_at, source, count, volcanoes, source_url, attribution, caveats, note}` from `getElevatedVolcanoes`. Each volcano: `{vnum, name, observatory, observatory_abbr, alert_level, color_code, updated, notice_type, notice_id, notice_url, notice_data_url, url, hans_url}`. |
| `volcano_list` | `query` (name substring), `region` (USGS region substring), `limit` (1–100, default 50) | `{ok, fetched_at, source, count, total, limit, truncated, filters, volcanoes, errors, source_urls, attribution, caveats, note}`. Each volcano: `{vnum, name, observatory, observatory_abbr, volcano_cd, region, lat, lon, elevation_m, nvews_threat, icao_coordinates, alert_level, color_code, updated, url, volcano_url, hans_url}`. |
| `volcano_detail` | `vnum` (required, 1–6 digits; normally six, e.g. `311120`) | `{ok, fetched_at, source, volcano, warnings, source_urls, attribution, caveats, note}`. The `volcano` record adds `description` (HTML stripped, capped), `description_truncated`, `hans_data_url`, `volcano_image_url`, `newest_notice_url`, `status_available`, `status_source`, `status_notice_url` and `latest_notice` (`{notice_id, title, type, type_code, sent_utc, url, highest_alert_level, highest_color_code, highest_note, volcano_codes, summary, summary_truncated}` or `null`). |

Handlers return a `hermes_sdk.ToolError` (never raise) with `details.reason` on failure: `invalid_arguments`, `not_found`, `network`, `http`, `too_large`, `bad_upstream_response`, `error`.

### Normalization

- `alert_level` is uppercased; expected official values are `NORMAL`, `ADVISORY`, `WATCH`, `WARNING`. USGS also publishes `UNASSIGNED` during monitoring outages and it is preserved.
- `color_code` is uppercased; expected values are `GREEN`, `YELLOW`, `ORANGE`, `RED`; `UNASSIGNED` is preserved.
- Missing values stay `null`. For `volcano_list`, `alert_level`/`color_code` are joined by `vnum` from `getMonitoredVolcanoes`; `null` means no current status row was published for that volcano — it is **not** an implied `NORMAL`/`GREEN`.
- `region` is the USGS region string (e.g. `Alaska - Aleutians`, `Hawaii`, `Washington`, `Northern Mariana Islands`). The API has no `state` field, so `volcano_list` filters on `region`.
- `updated` is ISO 8601 UTC derived from USGS `sent_unixtime` (falling back to the published timestamp string).
- `latest_notice.highest_alert_level` / `highest_color_code` are the notice-wide maxima published by HANS; for multi-volcano notices they may belong to another volcano. Per-volcano current status comes from `getMonitoredVolcanoes`.

## CLI

```bash
eva volcano status [--json]
eva volcano elevated [--json]
eva volcano list [--query TEXT] [--region TEXT] [--limit N] [--json]
eva volcano detail 311120 [--json]
```

Errors print `✗ …` and exit with status 1.

## Data sources (verified live 2027-01-02)

All endpoints are under `https://volcanoes.usgs.gov/hans-public/api/volcano` and require no key:

- `GET /getUSVolcanoes` — 170 US volcano/territory entries with `vnum`, `volcano_name`, `volcano_cd`, `obs_fullname`, `obs_abbr`, `region`, `latitude`, `longitude`, `elevation_meters`, `volcano_url`, `boilerplate`, `nvews_threat`, `icao_coordinates`. One entry has `vnum` `0` (unnumbered list entry).
- `GET /getMonitoredVolcanoes` — 69 status rows on the check date: 67 with a `vnum` plus two observatory-wide rows with a null `vnum` (`Alaskan Volcanoes`, `Cascade Range`). Fields include `alert_level`, `color_code`, `sent_utc`, `sent_unixtime`, `notice_type_cd`, `notice_identifier`, `notice_url`, `notice_data`.
- `GET /getElevatedVolcanoes` — 3 rows on the check date (Great Sitkin `311120` WATCH/ORANGE, Kilauea `332010` ADVISORY/YELLOW, Ahyi Seamount `284141` ADVISORY/YELLOW). Uses snake_case keys (`obs_fullname`, `volcano_name`, `vnum`, `alert_level`, `color_code`, `notice_url`, …).
- `GET /getVolcano/{vnumOrVolcanoCd}` — detail object with `boilerplate` HTML, `volcano_url`, `hans_url`, `hans_data_url`, `newest_notice_url`. Accepts a Smithsonian `vnum` or USGS `volcano_cd` (e.g. `311120` or `ak277`). An unknown identifier returns HTTP 200 with an **empty body**, which the plugin maps to `ToolError(reason="not_found")`.
- `GET /newestForVolcano/{vnumOrVolcanoCd}` — newest notice that includes the volcano, using camelCase keys (`noticeHtml`, `noticeTitle`, `noticeType`, `sentUtc`, `sent_unixtime`, `noticeId`, `noticeUrl`, `noticeTypeCd`, `noticeHighestAlertLevel`, `noticeHighestColorCode`, `noticeSections`, `volcanoCdsCsv`). Unknown or notice-less volcanoes return HTTP 200 with an empty body; detail returns `latest_notice: null`.
- Probed and **not routes** on 2027-01-02: `getVolcanoes` and `getVolcanoAlertLevel/{vnum}` both return HTTP 200 JSON `{"error": "Did not find volcano/..."}`. Alert status therefore comes from `getMonitoredVolcanoes` / `getElevatedVolcanoes`, not from a per-volcano alert endpoint.
- Docs page: <https://volcanoes.usgs.gov/hans-public/api/volcano/>.

Coverage is USGS-monitored US volcanoes and US territories (Alaska, Hawaii, Cascades, California, Yellowstone, Northern Mariana Islands, American Samoa). It is not a global catalogue. Smithsonian GVP (<https://volcano.si.edu/>) is included as link-only context in `volcano_status` and is not integrated; the plugin does not fabricate global alert levels.

## Settings (`plugins.entries.volcano-watch.settings`)

| Key | Type | Default | Notes |
|---|---|---|---|
| `request_timeout_seconds` | int | 25 | Per-request HTTP timeout, 1–120 seconds. |

Set with `eva config set --force plugins.entries.volcano-watch.settings.request_timeout_seconds 30`.

## Safety caveats

- **Official observatory warnings prevail.** Alert levels and color codes are official USGS values, but HANS interim updates may lag observatory activity. For eruptions and life-safety decisions, follow the official observatory (AVO, HVO, CVO, CalVO, YVO, NMI) and the USGS Volcano Hazards Program.
- **Not for aviation.** Aviation color codes are context only; pilots and dispatchers must use official NOTAMs, SIGMETs, volcanic ash advisories and observatory advisories.
- **US coverage only.** USGS HANS does not list volcanoes outside USGS-monitored US volcanoes/territories; no global status is invented.
- **Null is not NORMAL.** A volcano without a `getMonitoredVolcanoes` row has `alert_level: null` and `color_code: null`; do not report it as normal/green.
- **Notice maxima.** Multi-volcano notices publish the highest alert level/color for the whole notice; use the per-volcano status from `getMonitoredVolcanoes` for this volcano.

## Privacy, transport and disclosure

- Production transport is Python standard library `urllib` only: HTTPS GET to `volcanoes.usgs.gov`, `urlencode`/quoted path segments, default 25 s timeout, 8 MiB response cap, descriptive `User-Agent` (`EvaVolcanoWatch/0.1`).
- Keyless public API; no secrets, no credentials, no personal data collected. Tool arguments are only a name/region filter, a limit or a Smithsonian vnum.
- No cache, no files written, no telemetry, no subprocesses, no background polling, no extra dependencies. Each data tool call fetches live.
- The plugin returns USGS public data and links; attribution: USGS Volcano Hazards Program and the USGS volcano observatories. Plugin code is MIT (Akita Labs). No government logos bundled.
- Safety scan note: the plugin contains no `subprocess`, `shell`, `eval` or dynamic network targets; all request URLs are built from fixed HTTPS bases and validated numeric vnums.

## Tests (offline)

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/volcano-watch/tests -q
```

Tests inject a fake fetcher / monkeypatch `urllib.request.urlopen` and never hit the network. They cover endpoint shapes, normalization, joins, error mapping, ToolError returns, CLI formatting/exit codes and manifest/tool/CLI registration.

## Platform notes

Pure Python standard library; no OS-specific code or optional dependencies. Works on NetBSD, FreeBSD/Adamantium, Linux, macOS and Windows wherever Eva runs.
