# country-desk

Eva plugin `country-desk` — keyless country profiles and postal lookups (toolset `country`): `country_status`, `country_lookup`, `country_search`, `postal_lookup`, plus the `eva country status|lookup|search|postal` CLI. See `plugin.yaml`.

## Sources (verified 2027-01-02)

- **Country data — REST Countries v3.1 dataset.** The legacy `https://restcountries.com/v3.1/*` HTTP API is retired: every request now redirects to a static legacy JSON stub that returns HTTP 200 with `{"success": false, "errors": [{"code": "countries.version_deprecated", ...}]}`. REST Countries v5 (`https://api.restcountries.com/countries/v5`) requires a bearer API key (401 `general.auth_key_missing` without one), and its public demo key returns one fixed Canada sample for any query. The plugin therefore reads the keyless 250-record `countriesV3.1.json` dataset from the `restcountries/restcountries` GitHub repository (raw.githubusercontent.com, with a cdn.jsdelivr.net mirror fallback). REST Countries is community-maintained and not authoritative; the dataset snapshot's dynamic fields (population) can lag.
- **Postal data — Zippopotam.us.** `GET https://api.zippopotam.us/{country}/{postal_code}` for the 70 country codes listed on zippopotam.us (embedded allowlist). Community GeoNames-derived data, not a postal authority. Code formats vary: US 5-digit ZIP (no ZIP+4), CA first-3 FSA (`M5V`), GB outward code (`SW1A`), CZ with a space (`100 00`); full UK/CA codes return 404 and become `not_found`.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `country_status` | none | Sources, coverage, limits, caveats, `verified`, `verified_notes`, `notes` (no network). |
| `country_lookup` | `code?` (alpha-2, alpha-3 or ccn3) or `name?` (exactly one) | Normalized profile: `{name, official_name?, codes:{cca2, cca3, ccn3?}, capital[], region, subregion?, population, area_km2, languages[], currencies[{code, name, symbol?}], timezones[], borders[], latlng?, flag_png?, flag_svg?, map_url?, driving_side?, calling_code?, source, source_url}`. |
| `country_search` | `query?`, `region?`, `limit?` (1-50, default 20) | `{ok, service, query, region, limit, count, total_matched, results:[{name, cca2, cca3, capital[], region, subregion?, population}], source, source_url, note?}` sorted by name. |
| `postal_lookup` | `country_code`, `postal_code` | `{ok, service, country, country_code, postal_code, count, places:[{name, state?, state_abbr?, lat?, lon?}], source, source_url, note?}`; places capped at 50. |

Errors are returned as `hermes_sdk.ToolError` with `details.reason` (`invalid_code`, `invalid_name`, `invalid_input`, `invalid_query`, `invalid_region`, `invalid_limit`, `invalid_country`, `invalid_postal`, `ambiguous`, `not_found`, `rate_limited`, `http_error`, `network_error`, `response_too_large`, `invalid_response`, `invalid_url`, `internal_error`) and `details.status` when upstream answered.

## CLI

`eva country status [--json]`
`eva country lookup <code-or-name> [--code CODE] [--name NAME] [--json]`
`eva country search [--query TEXT] [--region REGION] [--limit N] [--json]`
`eva country postal <country_code> <postal_code> [--json]`

Failures exit 1 with `✗ …`; `--json` prints the full payload.

## Tests

```sh
cd /srv/eva-agent && timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest \
  --python /srv/eva-home/installs/c4b83665aad36203/environments/287b8834ab3840bbada057fcf608c3c9/venv/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/country-desk/tests -q
```

Offline only: tests monkeypatch `store.fetch_json` and `urllib.request.urlopen`; no network, telemetry, subprocesses or disk writes in production code (stdlib `urllib`, HTTPS, descriptive `User-Agent: EvaCountryDesk/0.1`, per-request timeout, 8 MiB response cap).
