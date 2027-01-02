# toxic-desk

Eva plugin `toxic-desk` — U.S. EPA Envirofacts environmental data: Toxics Release
Inventory (TRI) facilities and annual release records plus EPA SEMS/Superfund sites
for a U.S. state. Keyless, read-only, no API key, no database.

## Install

From Eva Market (when published) or from this checkout:

```bash
eva plugins install toxic-desk --enable
# or, from a local clone:
eva plugins validate /path/to/plugins/toxic-desk --require-sdk
cp -R plugins/toxic-desk "$HERMES_HOME/plugins/toxic-desk"
eva plugins enable toxic-desk
```

Requires Eva / `hermes_sdk` >= 1.1.0. No Python dependencies beyond the standard
library.

## Tools (toolset `toxic-desk`)

| Tool | Arguments | Returns |
|---|---|---|
| `toxic_status` | none (no network) | `{ok, plugin, version, verified_at, checked_at, coverage, limits, verified_tables, unavailable_tables, sources, settings, caveats, disclaimers}`. Verified tables, coverage, row limits, data-lag and exposure/medical-advice caveats. |
| `toxic_facilities` | `state` (2-letter USPS code), optional `query` (facility name substring), `limit` (1–25, default 15) | `{ok, fetched_at, source, state, query, count, limit, facilities:[{source:"TRI", id, tri_facility_id, name, state, address?, city?, county?, zip?, lat?, lon?, closed?}], source_url, note}`. |
| `toxic_releases` | `state` (2-letter code), optional `chemical` (name substring), `year` (default 2025), `limit` (1–25, default 15) | `{ok, fetched_at, source, state, year, year_defaulted, chemical, count, limit, releases:[{source:"TRI", facility_id, facility?, city?, county?, state, chemical, medium, total_release, year?, basis?, doc_ctrl_num?}], source_url, note}` sorted highest quantity first. |
| `toxic_superfund` | `state` (2-letter code), optional `query` (site name substring), `limit` (1–25, default 15) | `{ok, fetched_at, source, state, query, count, limit, sites:[{source:"SEMS", site_id, epa_id?, name, state, address?, city?, county?, zip?, status?, npl_status_code?, non_npl_status?, lat?, lon?, archived?}], source_url, note}`. |

All handlers return a `hermes_sdk.ToolError` (`{message, details:{reason}}`) instead of
raising. Error reasons: `invalid_state`, `invalid_year`, `not_found`, `http`, `network`,
`too_large`, `bad_upstream_response`, `error`.

`lat`/`lon` for TRI facilities are signed decimal degrees. EPA stores western longitudes
as positive numbers in `pref_longitude`/`fac_longitude`; the plugin negates them for U.S.
states and PR/VI/AS, while GU/MP remain positive. When preferred decimal coordinates are
missing, the legacy `fac_latitude`/`fac_longitude` DDMMSS integers are parsed (e.g.
`373644` → `37.612222`). `closed` comes from `fac_closed_ind=1`.

## CLI

```bash
eva toxic status [--json]
eva toxic facilities CA [--query "metal finishing"] [--limit 10] [--json]
eva toxic releases CA --chemical toluene --year 2024 [--limit 10] [--json]
eva toxic superfund NJ --query landfill [--limit 10] [--json]
```

Errors print `✗ …` and exit 1.

## Data sources (live-verified 2027-01-02)

### Legacy Envirofacts `efservice`

- `https://enviro.epa.gov/enviro/efservice/` answered **HTTP 301** to
  `https://data.epa.gov/efservice/`; every tool call goes straight to the documented
  DMAP-EF REST API at `https://data.epa.gov/dmapservice/` instead.
- Verified HTTP 200 JSON lists on `data.epa.gov/efservice/`:
  - `TRI_FACILITY/state_abbr/CA/rows/0:2/JSON` — facility fields include
    `tri_facility_id`, `facility_name`, `street_address`, `city_name`, `county_name`,
    `state_county_fips_code`, `state_abbr`, `zip_code`, `region`, `fac_closed_ind`,
    `fac_latitude`, `fac_longitude`, `pref_latitude`, `pref_longitude`.
  - `TRI_REPORTING_FORM/rows/0:0/JSON` — per-chemical annual form fields include
    `doc_ctrl_num`, `tri_facility_id`, `tri_chem_id`, `cas_chem_name`, `reporting_year`,
    `form_type_ind`, `active_status`. **No `state_abbr` column exists on this table.**
    The legacy filter `TRI_REPORTING_FORM/state_abbr/CA/rows/0:2/JSON` returned
    non-CA rows (IL, VA, PA) because unknown columns are silently ignored — do not use it
    for state filtering.
  - `TRI_RELEASE_QTY/rows/0:0/JSON` — `doc_ctrl_num`, `environmental_medium`,
    `water_sequence_num`, `release_range_code`, `total_release`, `release_na`,
    `release_basis_est_code`, `non_prod_release`. Many rows have `total_release: null`
    (`release_na=1` for not applicable, or a range code for small releases).
  - `TRI_CHEM_INFO`, `TRI_TRANSFER_QTY` also answered HTTP 200.
- Tables returning **HTTP 404** `{"error": "… The table is not available."}`:
  - `SEMS_ACTIVE_SITES` (tried with `state_code/NJ` and unfiltered) →
    verified replacement `sems.envirofacts_site` on dmapservice.
  - `TRI_REPORTING` → verified replacement `tri.tri_reporting_form`.
  - `TRI_RELEASE` → verified replacement `tri.tri_release_qty`.

### DMAP-EF REST API (`dmapservice`)

Documented at `https://www.epa.gov/enviro/envirofacts-data-service-api`. Format:
`https://data.epa.gov/dmapservice/<program.table>/<filters>/[join/...]/[sort/...]/<first>:<last>`.
Filters use `/column/operator/value`; operators verified include `equals`, `contains`
(case-insensitive substring), `beginsWith`, `greaterThanEqual`; ranges are **1-based**
(`/1:25`).

- Facilities: `tri.tri_facility/state_abbr/equals/CA[/and/facility_name/contains/METAL]/sort/facility_name:asc/1:N`
  returned matching CA facilities (`HP METAL FINISHING CO`, `REID METAL FINISHING`,
  ...). Spaces encoded as `%20` work.
- Superfund: `sems.envirofacts_site/fk_ref_state_code/equals/NJ[/and/name/contains/landfill]/sort/site_id:asc/1:N`
  returned NJ SEMS sites. Fields verified: `site_id`, `epa_id`, `name`, `street_addr_txt`,
  `city_name`, `county_name`, `fk_ref_state_code`, `zip_code`,
  `primary_latitude_decimal_val`, `primary_longitude_decimal_val`, `npl_status_code`,
  `npl_status_name`, `non_npl_status_name`, `archived_ind`, `archived_date`. Note the
  state column is `fk_ref_state_code` — `state_code` and `state_abbr` return HTTP 500
  "column does not exist", and the site-name column is `name` (`primary_name` does not
  exist).
- Releases: the verified three-table join order is
  `tri.tri_reporting_form/reporting_year/equals/<YYYY>[/and/cas_chem_name/contains/<chem>]`
  `/join/tri.tri_facility/state_abbr/equals/<ST>`
  `/join/tri.tri_release_qty/release_na/equals/0/and/total_release/greaterThanEqual/0`
  `/sort/tri.tri_release_qty.total_release:desc/1:N`.
  - Filters bind to the most recently joined table, and the starting table matters:
    `tri.tri_reporting_form` joins `tri.tri_facility` on `tri_facility_id`, and
    `tri.tri_release_qty` on `doc_ctrl_num`. Starting from `tri.tri_facility` and appending
    `/join/tri.tri_release_qty` fails with "tables … could not be joined as no match
    between columns was found".
  - Live examples (2024): CA sorted numeric releases included
    `CHEMICAL WASTE MANAGEMENT INC` Asbestos (friable) RCRA C `4860749.12`, and Toluene
    search returned `TESLA INC` 13175.9 (AIR FUG). Latest `reporting_year` sorted descending
    was **2025**; 2025 CA rows were also present. Legacy data dates to 1987.
- Coverage: TRI facility and SEMS rows were verified non-empty for CA, DC, PR, VI, GU, AS
  and MP; unknown 2-letter codes return `[]`.

## Settings

Set with `eva config set --force plugins.entries.toxic-desk.settings.<key> <value>`.

| Setting | Type | Default | Description |
|---|---|---|---|
| `request_timeout_seconds` | int | 20 | Per-request timeout (clamped 1–120 s). |

## Caveats

- **TRI is self-reported annual data.** Facilities report releases for a reporting year
  (latest verified: 2025); EPA publishes in late July and revises through the autumn.
  Nothing here is real-time and updates can lag.
- **Not an exposure or medical assessment.** Release totals are on-site quantities
  reported by the facility for one medium (air, water, land, underground injection, RCRA);
  they exclude off-site transfers (`TRI_TRANSFER_QTY`) and say nothing about actual
  exposure, toxicity or health risk. For health concerns consult a clinician or
  public-health authority.
- **Units.** TRI release quantities are pounds for most chemicals; dioxin and
  dioxin-like compounds are reported in grams (40 CFR Part 372).
- **Numeric rows only.** `toxic_releases` excludes `release_na=1` and range-coded rows
  (`total_release: null`); absence of a facility/chemical is not proof of zero releases.
- **Facilities include closed sites.** `TRI_FACILITY` contains any facility that reported
  at least once since 1987; `closed: true` marks `fac_closed_ind=1`.
- **SEMS is broader than the NPL.** `sems.envirofacts_site` includes NPL, non-NPL and
  archived records (`archived: true`); `status` is `npl_status_name`. Not every record is
  an active Superfund cleanup site and statuses change.
- **Coordinates vary.** EPA's decimal fields are preferred; DDMMSS fallback positions
  have variable accuracy. Do not use for precise siting or navigation.
- **Legacy table names.** `SEMS_ACTIVE_SITES`, `TRI_REPORTING` and `TRI_RELEASE` are not
  available on `efservice` (HTTP 404); use the verified dmapservice tables above.

## Disclosure

Read-only HTTPS `GET` requests with a timeout only to the fixed host `data.epa.gov`
(DMAP-EF REST API); the legacy `enviro.epa.gov` host is documented in `toxic_status` but
never fetched. No API keys, credentials, files, cache, database, telemetry or
subprocesses. Tool arguments never contain URLs and cannot redirect the request.

## Tests

Offline (fake fetcher and monkeypatched `urllib.request.urlopen`; no network):

```bash
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/toxic-desk/tests -q
```

## Platform notes

Pure Python standard library (`json`, `urllib`, `datetime`, `re`, `math`); no compiled
extensions. Works on NetBSD, FreeBSD, Linux, macOS and Windows wherever Eva runs.
