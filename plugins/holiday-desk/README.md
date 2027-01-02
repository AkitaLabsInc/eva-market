# holiday-desk

Eva plugin `holiday-desk` — worldwide public holidays through the keyless **Nager.Date API v3** (`https://date.nager.at/api/v3`). Tools (toolset `holiday`): `holiday_status`, `holiday_countries`, `holiday_list`, `holiday_next`, `holiday_long_weekend`; CLI: `eva holiday status|countries|list|next|long-weekend`.

Nager.Date is a **community-maintained** open-source project, not an official government source. Coverage and regional/local holidays vary; verify legal, payroll, travel and visa-sensitive dates against official sources.

## Install

```bash
eva plugins install holiday-desk --enable      # once published to the catalog
# or validate / run a local checkout:
eva plugins validate /srv/eva-market/plugins/holiday-desk --require-sdk
```

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `holiday_status` | none | `{ok, plugin, keyless, source, api_base, coverage, limits, timeout_seconds, sources, caveats, verified, verified_notes, notes}`. No network call. |
| `holiday_countries` | `query?` (name substring or exact code), `limit?` (1-200, default 200) | `{ok, service, query, limit, count, matched, total, countries, source, request_url, note?}`; each country is `{code, name}`, sorted by name. |
| `holiday_list` | `country` (ISO2, required), `year?` (2020-2035, default current UTC year) | `{ok, service, country, year, count, regional_count, holidays, source, request_url, note?}`; each holiday is `{date, name, local_name?, global?, types?, counties?}`, sorted by date. |
| `holiday_next` | `country?` (ISO2; omit for worldwide), `limit?` (1-10, default 10) | `{ok, service, scope, country, limit, count, total, holidays, source, request_url, note?}`; each row is `{date, name, local_name?, global?, types?, counties?, country_code, country_name?}`, sorted by date/country/name. |
| `holiday_long_weekend` | `country` (ISO2, required), `year?` (2020-2035, default current UTC year) | `{ok, service, country, year, count, long_weekends, source, request_url, note?}`; each suggestion is `{start_date, end_date, day_count, need_bridge_day, bridge_days}`, sorted by start date. |

- Country codes are validated against `^[A-Za-z]{2}$` and upper-cased; unknown codes return a `not_found` tool error (the plugin checks `AvailableCountries` when `NextPublicHolidays/{country}` answers 404/500).
- `global=false` rows are regional/local holidays applying only in the listed ISO 3166-2 `counties`; `types` can be `Public`, `Bank`, `School`, `Authorities`, `Optional`, `Observance`.
- `NextPublicHolidaysWorldwide` covers today through the next 7 days inclusive (8 calendar dates observed 2027-01-02); `NextPublicHolidays/{country}` returns roughly a year ahead. Upstream ordering is not guaranteed — the plugin sorts client-side.
- `holiday_next` adds `country_name` from `AvailableCountries` on a best-effort basis (omitted if that extra call fails).
- Years outside 2020-2035 are rejected even though the API answered 2019/2036 during probes. Errors are returned as `ToolError` (never raised) with `details.reason` and `details.status` when available.

## CLI

```bash
eva holiday status [--json]
eva holiday countries [canada] [--limit 200] [--json]
eva holiday list CA --year 2027 [--json]
eva holiday next [--country CA] [--limit 10] [--json]
eva holiday long-weekend CA --year 2027 [--json]
```

Errors exit `1` with `✗ …`; `--json` prints the full tool payload.

## Data source, limits and disclosure

- Endpoints (keyless, read-only HTTPS GET, stdlib `urllib` only): `.../AvailableCountries`, `.../PublicHolidays/{year}/{country}`, `.../NextPublicHolidaysWorldwide`, `.../NextPublicHolidays/{country}`, `.../LongWeekend/{year}/{country}` on `https://date.nager.at/api/v3`.
- Only `https://date.nager.at/api/v3/` URLs are accepted; descriptive `User-Agent`, per-request timeout, 4 MiB response cap. No API keys, telemetry, subprocesses or disk writes.
- Live-verified 2027-01-02: `AvailableCountries` had **205** entries (not ~110); `PublicHolidays/2027/CA` had 31 rows mixing global and county-scoped holidays; `LongWeekend` is live and returns `{startDate, endDate, dayCount, needBridgeDay, bridgeDays}`; `NextPublicHolidaysWorldwide` returned 82 rows for 2027-01-02..2027-01-09 unsorted; unknown countries behave inconsistently (`PublicHolidays` 404, `NextPublicHolidays` 500 empty). See `holiday_status` for probe notes.
- Nager's website now advertises a v4 API at `https://nagerholidays.com/api/v4/Holidays/{CountryCode}/{Year}`; this plugin uses only the briefed `date.nager.at` v3 endpoints (`/Version` reported `2.46.0`).

## Settings

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `request_timeout_seconds` | int | 20 | Per-request timeout, clamped 5-120. |

Set with `eva config set --force plugins.entries.holiday-desk.settings.request_timeout_seconds 30`.

## Caveats

- Community-maintained data: dates can lag, move or be missing; verify official government/embassy sources before acting.
- Regional/local holidays are only in the listed counties and may be incomplete; dates are local calendar dates with no time zones.
- Long-weekend bridge days are Nager.Date's suggestion — confirm they are non-working days for the relevant office or school.

## Platform and tests

Pure stdlib Python; works on NetBSD, FreeBSD, Linux, macOS and Windows (no platform-specific code, no extra dependencies). Offline tests:

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/holiday-desk/tests -q
```
