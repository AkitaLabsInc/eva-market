# uscg-notice

Eva plugin `uscg-notice` — U.S. marine safety notices from verified keyless public sources: NOAA/NWS active marine alerts, USCG Boating Safety recalls and USCG NAVCEN daily LNM discrepancies/temporary changes. See `plugin.yaml`.

Tools (`uscg-notice` toolset): `uscg_status`, `uscg_alerts`, `uscg_recalls`, `uscg_notices`.
CLI: `eva uscg status|alerts|recalls|notices`.

## Sources (verified live 2027-01-02)

| Source | Endpoint | Keyless | Observed |
| --- | --- | --- | --- |
| NOAA/NWS active marine alerts | `https://api.weather.gov/alerts/active?status=actual&message_type=alert&region_type=marine` | yes (UA required) | HTTP 200, 259 active marine alerts at ~17:22 UTC (Small Craft Advisory 169, Gale Warning 55, Brisk Wind Advisory 24, Heavy Freezing Spray Warning 7, Storm Warning 3, Marine Weather Statement 1) |
| NOAA/NWS marine zones | `https://api.weather.gov/zones/marine` | yes | HTTP 200, 699 zones (130 offshore, 569 coastal); ids match `[A-Z]{3}[0-9]{3}` |
| NOAA/NWS alert filters | `…/alerts/active?...&area=LM`, `…&zone=ANZ335` | yes | HTTP 200: `area=LM` → 2 Small Craft Advisories; `zone=ANZ335` → 1 |
| USCG Boating Safety recalls | `https://uscgboating.org/content/recalls.php` (+ `recalls-details.php?id={number}`) | yes | HTTP 200, 30,571 bytes HTML; "Records Found: 01706"; 25 rows on page 1 (newest `26MF0631`, opened 2026-12-11); detail page HTTP 200 |
| USCG NAVCEN LNM XML | `https://navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml` | yes (browser-compatible UA) | HTTP 200, `application/xml`, 2,675,383 bytes, declared WINDOWS-1252, `<WEEK>11/25</WEEK>`, 4,123 `DISCREPANCY` + 147 `TEMPORARY_CHANGE` records |

Link-only (not fetched by this plugin): weekly Local Notices to Mariners PDFs (`https://navcen.uscg.gov/local-notices-to-mariners-by-cg-district`), Broadcast Notice to Mariners (`https://navcen.uscg.gov/broadcast-notice-to-mariners`, VHF Ch 16/22 + sector GovDelivery RSS via `https://navcen.uscg.gov/subscribe-email-rss-feeds`), Marine Safety Information Bulletins (`https://uscg.mil/Homeport/Marine-Safety-Information-Bulletins`), and USCG news (`https://news.uscg.mil/`).

Caveats from the live probe:

- **No verified USCG news RSS.** `news.uscg.mil` and `https://www.uscg.mil/Resources/Boating-Safety/` returned HTTP 403 from the Eva host on 2027-01-02; the `uscg.mil` ArticleCS RSS endpoint returned an empty body, an empty channel, or an unrelated Navy channel. The plugin does not use USCG RSS; recalls and LNM XML come from `uscgboating.org` and `navcen.uscg.gov` instead.
- **NAVCEN WAF / User-Agent:** a plain descriptive UA (`Eva USC&G Notice/0.1 …`) received HTTP 403; `Mozilla/5.0 (compatible; Eva-USCG-Notice/0.1; contact@example.invalid)` received HTTP 200. The plugin sends the latter to **all** its sources. Use the bare host `navcen.uscg.gov` — `www.navcen.uscg.gov` paths returned 403/404 and the old `/lnm` path is gone.
- **NWS API parameter rules:** `area` is an NWS **marine area code** (`AM, AN, GM, LC, LE, LH, LM, LO, LS, PH, PK, PM, PS, PZ, SL`), not a state code; combining `area` with `region_type` or `zone` is rejected by the API with HTTP 400, so the plugin sends exactly one of `area`, `zone` or `region_type=marine`. `event` is filtered locally (case-insensitive substring) after fetching. The active-alerts endpoint has no `limit` parameter; the plugin fetches the full active set (≈1 MB for `region_type=marine`) and truncates locally.
- **LNM XML is partial by design:** it contains only **open discrepancies and temporary changes**, updated daily — not the complete weekly Local Notice to Mariners. `WEEK` is the LNM week designation as published (e.g. `11/25`); `LNM_START_DATE` is `MM/YY` as published.
- **Recalls page is partial:** `recalls.php` shows the 25 most recent rows on page 1 of 69 (1,706 total). The optional `query` filters only that first page; no match is not proof an older recall does not exist. The listing's `Problem 1` column was often blank; each recall's `url` opens the detail page with disposition, units and campaign dates (the plugin does not fetch each detail page).
- **HTML/XML source fragility:** recalls are parsed from an HTML table (`HTMLParser`) and LNM notices from vendor XML; upstream markup changes surface as `bad_upstream_response` rather than invented data.
- **Element encoding:** LNM XML declares `WINDOWS-1252`; ElementTree decodes it from raw bytes. Response caps: 8 MiB JSON, 12 MiB XML, 2 MiB HTML.

## Configuration

| Setting | Default | Purpose |
| --- | --- | --- |
| `request_timeout_seconds` | 15 | Per-request timeout (1–120 s). |

No API key, account, or secret is used.

## Behaviour notes

- `uscg_status()`: no arguments, **no network**. Returns `{ok, plugin, version, keyless, coverage, sources, link_only, unavailable, timeout_seconds, limits, attribution, safety, disclaimers, caveats, notes}` with verified source details, link-only/blocked URLs and safety caveats.
- `uscg_alerts(area?, zone?, event?, limit?)`: queries NWS active alerts (`status=actual&message_type=alert`). `area` = marine area code; `zone` = marine zone id (`[A-Z]{3}[0-9]{3}`, e.g. `ANZ335`, `LMZ740`), mutually exclusive with `area`; `event` = local case-insensitive substring filter; `limit` clipped to 1–25 (default 10).
  - Returns `{ok, filters: {area, zone, event}, limit, count, matched, alerts, updated, source: "NOAA/NWS", url, attribution, note, safety}`.
  - Each alert: `{id, event, event_codes, headline, severity, urgency, certainty, areas, area_desc, onset, effective, expires, ends, sent, description_short, instruction_short, sender, url, source: "NWS marine"}`. `areas` splits `areaDesc` on `;`; `event_codes` prefers `eventCode.NationalWeatherService` codes (e.g. `SCY`, `GLW`); descriptions/instructions are HTML-stripped and capped at 400/300 chars.
  - Empty result is `{ok: true, count: 0, ...}` with a note that no active alerts matched — not a statement that conditions are safe.
  - Errors: `invalid_area`, `invalid_zone`, `invalid_request` (area + zone), `invalid_query`, `invalid_limit`, `bad_upstream_response`, `network`, `http`, `rate_limited`.
- `uscg_recalls(limit?, query?)`: reads `recalls.php` and parses the table headers `Number, MIC, Company Name, Model Name, Problem 1, Opened On`. `limit` clipped to 1–25 (default 10); `query` filters the fetched page locally.
  - Returns `{ok, query, limit, count, matched, page_size, total_records, recalls, source: "USCG Boating Safety", url, site, attribution, note, safety}`.
  - Each recall: `{id, title, company, mic, model, date, summary, url, source: "USCG Boating Safety"}`. `title` is `"{number}: {company} — {model}"` (falls back to the number); `date` is the opened date (`YYYY-MM-DD`); `summary` is `Problem 1` or null; `url` is the absolute `recalls-details.php?id=...` link (built from the number if the href is missing).
  - `page_size` is rows found on page 1 (25 live); `total_records` is the site's "Records Found" count (1,706 live) or null if absent.
- `uscg_notices(kind?, district?, query?, limit?)`: reads and parses the NAVCEN LNM XML. `kind` = `all` (default), `discrepancy` or `temporary` (also accepts `temporary_change`); `district` = USCG district number 1–20; `query` = local case-insensitive substring over id, aid name/type, waterway, status, light-list number, chart number/name, BNM reference, LNM start and cross-reference; `limit` clipped to 1–20 (default 10).
  - Returns `{ok, kind, district, query, limit, count, matched, totals: {discrepancies, temporary_changes, all}, lnm_week, notices, source: "USCG NAVCEN", url, page, attribution, note, safety}`.
  - Each notice: `{id, kind, aid_name, aid_type, district, light_list_number, waterway, latitude, longitude, status, chart: {number, name} | null, bnm_reference, lnm_start, cross_reference, url, source: "USCG NAVCEN"}`. `latitude`/`longitude` convert `DD-MM-SS.sssN/W` to signed decimal degrees (null when unusable); `kind` is `discrepancy` or `temporary_change`.
  - Errors: `invalid_kind`, `invalid_district`, `invalid_query`, `invalid_limit`, `bad_upstream_response`, `network`, `http`, `rate_limited`.

## Safety

**Not a live distress or navigation service.** For emergencies call **VHF Channel 16 (Mayday)**, 911, or the nearest Coast Guard unit. NWS marine alerts are automatic public feeds that may lag or omit updates; the LNM XML lists only open discrepancies and temporary changes; `recalls.php` shows only the latest 25 recalls. **Official USCG broadcasts (VHF Ch 16/22, NAVTEX, Broadcast Notice to Mariners), Local Notices to Mariners and NWS marine warnings/forecasts prevail.** Do not present an empty result as "safe" — say "no matching entries at fetch time".

## Transport and privacy

- Stdlib `urllib` only: HTTPS, User-Agent `Mozilla/5.0 (compatible; Eva-USCG-Notice/0.1; contact@example.invalid)` (see NAVCEN WAF caveat), per-request timeout, response caps, gzip bodies accepted.
- No API key, telemetry, subprocesses, extra dependencies or local files; requests go only to `api.weather.gov`, `uscgboating.org` and `navcen.uscg.gov` over HTTPS.

## Tests

Offline tests use an injected fake fetcher or a monkeypatched `urllib.request.urlopen`; no test touches the network. From the Eva checkout:

```
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/uscg-notice/tests -q
```
