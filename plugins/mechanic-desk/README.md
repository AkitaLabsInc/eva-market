# mechanic-desk

Eva plugin `mechanic-desk` — an all-makes vehicle mechanic lookup: VIN decode,
recalls, complaints, safety ratings, fuel economy, and OBD-II / symptom triage.
Seven tools on the `mechanic-desk` toolset and `eva mechanic status|vin|recalls|complaints|safety|fuel|diagnose`.

- **Version:** 0.1.0 · **Author:** Akita Labs · **Licence:** MIT
- **Network:** HTTPS GET only to the fixed public endpoints below (stdlib `urllib`, default 20 s timeout, 2 MiB cap)
- **Keys:** none — all APIs are keyless public data
- **Local files / cache / telemetry / subprocesses:** none
- **Platforms:** NetBSD, FreeBSD, Linux, macOS, Windows (pure Python stdlib + `hermes_sdk` / `pydantic`)

## Install

Install from the Eva Market catalog entry (when published) or copy this
directory into `$HERMES_HOME/plugins/mechanic-desk` and enable it with
`eva plugins enable mechanic-desk`. The CLI root is `mechanic`; it does not
conflict with any built-in Eva command (`eva --help` checked 2027-01-02).

## Tools

All handlers return a dict on success and `hermes_sdk.ToolError` (never raise)
on failure. CLI failures exit `1` with `✗ …`.

| Tool | Arguments | Returns |
|---|---|---|
| `mechanic_status` | none (offline) | Sources, live-verification notes, limits, config, caveats |
| `mechanic_vin` | `vin` | Normalized VIN decode fields, `missing_fields`, `warnings` |
| `mechanic_recalls` | `make`, `model`, `year`, `country?` (`us`\|`canada`\|`both`, default `both`) | US NHTSA recalls + honest Canada link-only block |
| `mechanic_complaints` | `make`, `model`, `year`, `limit?` (1–20, default 10) | Component counts, summary totals and recent complaints |
| `mechanic_safety` | `make`, `model`, `year` | NHTSA 5-star safety ratings per variant |
| `mechanic_fuel` | `year`, `make`, `model` | EPA fuel-economy variants with city/highway/combined MPG |
| `mechanic_diagnose` | `code?`, `symptom?` (at least one) | OBD-II meaning/causes/checks/urgency or symptom triage |

### `mechanic_vin`

`vin` must be exactly 17 letters/digits with no `I`, `O` or `Q`
(case-insensitive; outer whitespace trimmed). Validation happens locally before
any network call; invalid VINs return `ToolError invalid_vin`.

Fetches NHTSA vPIC `DecodeVinValuesExtended` and returns flat normalized fields:
`{ok, vin, make, model, model_year, trim, body_class, vehicle_type,
engine_cylinders, displacement_l, engine_hp, engine_model, engine_configuration,
fuel_type_primary, transmission_style, transmission_speeds, drive_type,
plant_country, plant_city, plant_state, manufacturer, gvwr, series, doors,
missing_fields, warnings, note, source, retrieved_at}`.

Missing NHTSA values are returned as `null` and listed in `missing_fields`;
vPIC's `ErrorCode`/`ErrorText` (for example a bad check digit) and
`AdditionalErrorText` become entries in `warnings`. Empty values mean NHTSA has
no data for the VIN — not that a feature is unavailable.

### `mechanic_recalls`

Required `make`, `model`, `year`; optional `country` (`us`, `canada`, `both`).

- **US (`us`):** NHTSA `recallsByVehicle` using the `modelYear` parameter (not
  `year`). Normalized records: `{country:'US', campaign_number, manufacturer,
  component, summary, consequence, remedy, notes, report_received_date,
  park_it, park_outside, over_the_air_update, make, model, model_year}`.
  `report_received_date` is converted from NHTSA's `DD/MM/YYYY` to `YYYY-MM-DD`.
- **Canada (`canada`):** link-only block (`status: 'link_only'`, `complete: false`,
  `count: null`, `recalls: []`) with links to
  <https://recalls-rappels.canada.ca/en> and the open.canada.ca CKAN dataset.
  See **Canadian recalls** below.
- **Both (`both`, default):** fetches US recalls and includes the Canada block;
  top-level `status` is `partial`, `complete: false`, `count`/`recalls` cover the
  US records actually retrieved.

Returns `{ok, query, country, status (ok|partial|link_only), complete, count,
recalls, us, canada, warnings, links, notes, retrieved_at}`.

**`recallsByVin` is not used:** `https://api.nhtsa.gov/recalls/recallsByVin?vin=…`
returns HTTP 403 `{"message":"Missing Authentication Token"}` (verified live
2027-01-02). Recalls are looked up by make/model/year only.

### `mechanic_complaints`

Fetches NHTSA `complaintsByVehicle` (`count` lowercase, `results` list; 2020
Honda Civic returned 245 records, ~270 KB). Component counts are computed
across all records returned by NHTSA (not just the limited slice), keeping
known compound names such as `FUEL SYSTEM, GASOLINE` and `SERVICE BRAKES,
HYDRAULIC` intact instead of splitting them on the comma. Recent complaints are
sorted by filing date, newest first.

Each complaint: `{odi_number, date_of_incident (YYYY-MM-DD|null),
date_complaint_filed, components (list), components_raw, summary_short (≤300
chars, word-truncated with …), crash, fire, injuries, deaths, manufacturer}`.

Returns `{ok, query, limit, limit_capped, count, matched, total_reported,
complaints, component_counts, summary ({crash_complaints, fire_complaints,
injuries, deaths}), warnings, note, source, retrieved_at}`. `count` is the
number returned; `matched` is all records fetched; `total_reported` is NHTSA's
`count`. `limit` is 1–20 (default 10); larger values are capped at 20 with a
warning and `limit_capped: true`. Complaints are self-reported and unverified —
not a defect rate.

### `mechanic_safety`

Lists NHTSA SafetyRatings variants for `year/make/model`, then fetches each
`VehicleId` detail (up to 12 variants). Each variant: `{vehicle_id, description,
detail_available, overall, front_crash_overall, front_crash_driver,
front_crash_passenger, side_crash_overall, side_crash_driver,
side_crash_passenger, side_pole, rollover, rollover_possibility,
dynamic_tip_result, esc, forward_collision_warning, lane_departure_warning,
complaints_count, recalls_count, investigation_count, not_rated_fields, notes,
model_year, make, model}`. Stars are 1–5 integers or `null` when NHTSA did not
publish that rating (strings like `"Not Rated"` or empty are **not** zero stars
and are listed in `not_rated_fields`). A failed detail request keeps the
variant with `detail_available: false` and explanatory `notes` instead of
aborting the other variants. No variants returns `count: 0` and a note.

### `mechanic_fuel`

Uses the fueleconomy.gov REST menus:

1. `GET /ws/rest/vehicle/menu/model?year=&make=&format=json` (falls back to the
   year's make menu to resolve make spelling/case if the model menu is empty);
2. `GET /ws/rest/vehicle/menu/options?year=&make=&model=&format=json` for each
   matched model (up to 4 models);
3. `GET /ws/rest/vehicle/{id}?format=json` for each option (up to 24 by
   default, setting `fuel_max_variants`).

Model matching is case-insensitive and punctuation-tolerant: `civic` matches
`Civic 2Dr`, `Civic 4Dr` and `Civic 5Dr`; `crv` matches `CR-V AWD` / `CR-V FWD`;
an exact match narrows to that model. Single-item menus can arrive as a JSON
object rather than a list — handled.

Each variant: `{vehicle_id, menu_model, option, year, make, model, base_model,
city_mpg, highway_mpg, combined_mpg, mpg_unit (MPG or MPGe), fuel_type,
fuel_type_secondary, annual_fuel_cost_usd, transmission, cylinders,
displacement_l, drive, vehicle_class}`. Optional values are `null` when EPA
does not publish them (e.g. cylinders/displacement for an EV). Returns
`{ok, query, matched_models, all_matched_model_count, option_count, count,
limit, truncated, failed_details, variants, warnings, source, note,
retrieved_at}`. EPA values are laboratory test estimates, not real-world MPG
guarantees.

Verified year coverage: 1984–2027 (2020 Honda Civic 4Dr returned 6 options;
vehicle 42149 = 30 city / 38 highway / 33 combined MPG, Regular Gasoline,
$1,550/year). The tool accepts years 1984–2035; a year with no EPA menu returns
`ToolError year_not_found`.

### `mechanic_diagnose`

Provide `code`, `symptom`, or both. `code` is validated as
`^[PBCU][0-3][0-9A-F]{3}$` (e.g. `P0301`, `B1234`, `C0035`, `U0100`).

**Code lookup order:**

1. **Embedded curated subset** (36 common generic codes: P0101, P0106, P0113,
   P0117, P0128, P0133, P0135, P0141, P0171/P0172/P0174/P0175, P0299, P0300,
   P0301–P0306, P0325, P0335, P0340, P0401, P0420/P0430, P0442, P0455, P0500,
   P0507, P0562, P0700, P0715, P0741, U0100, C0035) with meaning, system,
   likely causes, checks and urgency. No network needed.
2. **anetesa/obd2-fault-codes** JSON (CC BY 4.0, 298 codes: 290 P + 8 U; no
   B/C) for other valid P/U codes — meaning, system and severity
   (`low`→`ok to drive`, `medium`→`soon`, `high`→`stop driving now`).
3. **Wal33D/dtc-database** generic SAE files (`p_codes.txt`, `b_codes.txt`,
   `c_codes.txt`, `u_codes.txt`, MIT) for other P/B/C/U codes. Only the file
   for the code's family is fetched.

If live datasets are unreachable or a code is absent, the result is honest:
`found: false`, `meaning: null`, family-level likely causes/checks, warnings
naming what failed, and `code_scope` (e.g. `manufacturer-specific/reserved` for
`B1234`). Invalid code syntax returns `ToolError invalid_code`.

**Symptom triage:** 11 embedded rules — `no_start_battery`, `overheating`,
`brake_squeal_grinding`, `check_engine_light`, `misfire_rough_idle`,
`oil_leak_burning_smell`, `coolant_leak`, `ac_not_cold`,
`transmission_slipping`, `vibration`, `exhaust_smoke` — with aliases (e.g.
"won't start", "brakes grinding", "CEL", "A/C blowing warm", "white smoke").
Each returns `{ok, mode:'symptom', symptom, title, matched_query, likely_causes,
checks, urgency, see_a_professional, stop_driving_now_if, links, caveats,
disclaimer}`. Urgency is always one of `stop driving now`, `soon`,
`ok to drive`. Unknown text returns `ToolError unknown_symptom` listing the
supported keys.

When both `code` and `symptom` are supplied, top-level fields merge both
(`mode: 'code+symptom'`, `code`, `meaning`, `symptom`, merged `likely_causes` /
`checks` / `links`, urgency = the more severe) and include `code_result` and
`symptom_result`.

**Safety:** general information only — not a diagnosis and not a substitute for
an in-person inspection. Stop driving for smoke, fire, a strong burning smell,
overheating, a flashing check-engine light, brake/steering trouble or fluid
loss; airbags, high-voltage, fuel and A/C refrigerant systems need trained
technicians.

## CLI

```text
eva mechanic status [--json]
eva mechanic vin VIN | --vin VIN [--json]
eva mechanic recalls --make MAKE --model MODEL --year YEAR [--country us|canada|both] [--json]
eva mechanic complaints --make MAKE --model MODEL --year YEAR [--limit N] [--json]
eva mechanic safety --make MAKE --model MODEL --year YEAR [--json]
eva mechanic fuel --year YEAR --make MAKE --model MODEL [--json]
eva mechanic diagnose CODE|SYMPTOM | --code CODE [--symptom TEXT] [--json]
```

Examples:

```bash
eva mechanic status --json
eva mechanic vin 1HGCM82633A004352 --json
eva mechanic recalls --make honda --model civic --year 2020 --country us
eva mechanic complaints --make honda --model civic --year 2020 --limit 5
eva mechanic safety --make honda --model civic --year 2020
eva mechanic fuel --year 2020 --make Honda --model civic
eva mechanic diagnose P0301
eva mechanic diagnose --symptom "brake squeal/grinding" --json
```

## Settings

Set with `eva config set --force plugins.entries.mechanic-desk.settings.<key> <value>`.

| Setting | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 20 | Per-request HTTP timeout; clamped 5–60 s |
| `fuel_max_variants` | int | 24 | Max EPA vehicle detail requests per fuel lookup; clamped 1–60 |

No API keys or `.env` entries are required.

## Verified sources (live 2027-01-02)

| Source | Endpoint | Live verification |
|---|---|---|
| NHTSA vPIC VIN | `https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{VIN}?format=json` | `1HGCM82633A004352` → HTTP 200: 2003 Honda Accord EX-V6, 6 cyl, 3.0 L, 240 hp; `DriveType` missing; bad check digit sibling returns ErrorCode `1` with HTTP 200 |
| NHTSA recalls (US) | `https://api.nhtsa.gov/recalls/recallsByVehicle?make=&model=&modelYear=` | 2020 Honda Civic → HTTP 200 `Count: 5`; `recallsByVin?vin=…` → HTTP 403 `Missing Authentication Token` |
| NHTSA complaints | `https://api.nhtsa.gov/complaints/complaintsByVehicle?make=&model=&modelYear=` | 2020 Honda Civic → HTTP 200 `count: 245`, ~270 KB; unknown model → HTTP 400 |
| NHTSA SafetyRatings | `https://api.nhtsa.gov/SafetyRatings/modelyear/{year}/make/{make}/model/{model}` + `/SafetyRatings/VehicleId/{id}?format=json` | 2020 Honda Civic → 2 variants: 14819 (`2 DR FWD`), 14483 (`4 DR FWD`); detail returns 5★ overall/front/side/rollover |
| fueleconomy.gov | `/ws/rest/vehicle/menu/make`, `/menu/model`, `/menu/options`, `/vehicle/{id}?format=json` | 2020 Honda → 23 models; `Civic 4Dr` → 6 options; vehicle 42149 → 30/38/33 MPG, $1,550/yr; 2028 make menu → `null`; single option `menuItem` is an object |
| open.canada.ca CKAN | `https://open.canada.ca/data/api/3/action/package_search?q=motor%20vehicle%20safety%20recalls` | HTTP 200, 39 packages; Transport Canada Vehicle Recalls Database id `1ec92326-47ef-4110-b7ca-959fab03f96d` |
| anetesa OBD | `https://raw.githubusercontent.com/anetesa/obd2-fault-codes/main/data/codes.json` | HTTP 200 JSON list, 298 codes (290 P, 8 U), CC BY 4.0 |
| Wal33D OBD | `https://raw.githubusercontent.com/Wal33D/dtc-database/main/data/source-data/{p,b,c,u}_codes.txt` | HTTP 200: p 419,026 B, b 16,092 B, c 24,425 B, u 74,418 B; MIT; lines `CODE - Description` |

### Canadian recalls

Transport Canada publishes its Vehicle Recalls Database through open.canada.ca
CKAN (also a "Vehicle Recalls- Last 60 Days" dataset). Its resources include
`vrdb_full_monthly.csv`, `vrdb_60days_daily.csv` (~11.75 MB), XML, an old JSON
API at `data.tc.gc.ca/v1.3/...`, and an API guide. On 2027-01-02:

- CKAN `package_search` returned 39 packages and `package_show` returned the
  resources above;
- CKAN `datastore_search` for the CSV resource returned HTTP 404 (not found /
  not datastore-backed);
- the open.canada.ca resource download redirected to
  `opendatatc.tc.canada.ca`, and both `opendatatc.tc.canada.ca` and
  `data.tc.gc.ca` (HTTP and HTTPS) timed out from this host (12–25 s);
- the 60-day CSV alone is ~11.75 MB and the full monthly CSV has unbounded size,
  so fetching/filtering locally is not reliable or respectful.

Canadian recalls are therefore **link-only** to
<https://recalls-rappels.canada.ca/en> (verified HTTP 200) and the CKAN dataset
page. No HTML scraping and no large CSV/XLSX fetch is performed. US records are
still returned for `country=both`.

### OBD-II attribution

- **anetesa/obd2-fault-codes** — CC BY 4.0. Required credit:
  `Fault code names: AI ELM (aielm.online), CC BY 4.0`.
  <https://github.com/anetesa/obd2-fault-codes> · <https://aielm.online/en/codes>
- **Wal33D/dtc-database** — MIT, Copyright (c) 2024 Wal33D (Waleed Judah).
  <https://github.com/Wal33D/dtc-database>
- **Embedded subset** — written for Mechanic Desk as a small fallback covering
  common generic codes; limited coverage, not SAE J2012 text. Use the links
  above for the full generic lists.

## Privacy, safety and disclosure

- Read-only lookups; no accounts, no writes, no telemetry, no subprocesses, no
  local files or cache, no extra dependencies.
- Outbound requests go only to the fixed hosts in `store.py` (NHTSA, EPA,
  raw.githubusercontent.com); user input is validated and `urlencode`/`quote`d
  before being placed in a URL. There is no user-supplied URL fetch.
- Vehicle queries are sent to public US government APIs; treat make/model/year
  and VIN as public query data. Complaint text and recall text are NHTSA data
  and may contain owner descriptions; `summary_short` truncates complaint text.
- This plugin is not a diagnosis, legal or safety certification. Recalls must
  be confirmed with the official NHTSA/Transport Canada VIN lookup; safety star
  ratings cover only what NHTSA tests; complaints are unverified; OBD/symptom
  guidance is general information and safety-first.

## Tests

Offline suite (fake fetcher + monkeypatched `urllib.request.urlopen`; no
network):

```bash
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/mechanic-desk/tests -q
```

Platform notes: stdlib-only code (`urllib`, `json`, `re`, `gzip`); works on
NetBSD, FreeBSD, Linux, macOS and Windows. Tests import `hermes_sdk` from the
Eva checkout and use `FakeServices`/`TestHost`.
