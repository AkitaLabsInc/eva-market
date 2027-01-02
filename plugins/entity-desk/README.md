# entity-desk

Eva plugin `entity-desk` — global legal-entity lookup through the keyless **GLEIF LEI API v1**. Tools (toolset `entity`): `entity_status`, `entity_search`, `entity_detail`, `entity_relationships`; CLI: `eva entity status|search|detail|relationships`.

An LEI record is an identity record maintained by GLEIF and the entity's managing LOU, **not** a company-registry extract. Coverage varies, records are self-reported/LOU-validated, and status, relationships and registry facts must be verified against the live GLEIF record and official registries.

## Install

```bash
eva plugins install entity-desk --enable      # once published to the catalog
# or validate / run a local checkout:
eva plugins validate /srv/eva-market/plugins/entity-desk --require-sdk
```

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `entity_status` | none | `{ok, plugin, keyless, source, api_base, coverage, lei_format, limits, timeout_seconds, sources, caveats, verified, verified_notes, notes}`. No network call. |
| `entity_search` | `query` (legal name, required), `country?` (ISO2), `page?` (1-10000, default 1), `limit?` (1-25, default 10) | `{ok, service, query, country, page, limit, count, total, pages, results, source, request_url, note?}`; each result is `{lei, name, country, city, status, entity_status, registration_status, jurisdiction, url}`. |
| `entity_detail` | `lei` (20 alphanumeric chars, required) | `{ok, service, source, lei, name, legal_address, headquarters_address, jurisdiction, legal_form, entity_status, registration_status, initial_registration, last_update, next_renewal, managing_lou, category, registered_as, registered_at, conformity_flag, other_names, url, request_url}`. |
| `entity_relationships` | `lei` (required), `limit?` (1-25, default 25) | `{ok, service, source, lei, name, parent, children, children_total, truncated, limit, url, request_url, note?}`; `parent` is `{lei, name?}` or null, `children` is `[{lei, name?}]`. |

- `status` is an alias of `entity_status` (GLEIF `entity.status`, e.g. `ACTIVE`); `registration_status` is GLEIF `registration.status` (e.g. `ISSUED`, `LAPSED`).
- Addresses normalize to `{lines, city, region, country, postal_code}`; `legal_form` is `{id, other}` or null.
- Search uses `filter[entity.legalName]` (optional `filter[entity.legalAddress.country]`), sent percent-encoded via `urlencode`; GLEIF accepts both encoded and literal brackets. Name filtering is not a ranked identity lookup — confirm with `entity_detail`.
- `entity_relationships` treats `direct-parent` HTTP 404 with `errors[0].detail = "Related resource not found"` as “no reported parent”; a bare 404 is reported as `endpoint_unavailable`. Relationships are accounting-consolidation reports, not a complete ownership chart, and a reporting exception can hide a parent.
- LEI validation is format-only (`^[A-Z0-9]{20}$`, case-insensitive input upper-cased); ISO 7064 check digits are not verified.
- Errors are returned as `ToolError` (never raised) with `details.reason` and, when the upstream answered, `details.status`. Zero search matches return `count=0` with a `note`.

## CLI

```bash
eva entity status [--json]
eva entity search "Apple Inc." [--country US] [--page 1] [--limit 10] [--json]
eva entity detail HWUPKR0MPOU8FGXBT394 [--json]
eva entity relationships 5493001KJTIIGC8Y1R12 [--limit 25] [--json]
```

Errors exit `1` with `✗ …`; `--json` prints the full tool payload. The human record page is `https://search.gleif.org/#/record/{LEI}`.

## Data source, limits and disclosure

- Endpoints (keyless, read-only HTTPS GET, stdlib `urllib` only): `https://api.gleif.org/api/v1/lei-records` (search), `.../lei-records/{lei}` (detail), `.../lei-records/{lei}/direct-parent`, `.../lei-records/{lei}/direct-children?page[size]=N&page[number]=1`.
- Only `https://api.gleif.org/api/v1/` URLs are accepted; descriptive `User-Agent`, per-request timeout, 4 MiB response cap. No API keys, telemetry, subprocesses or disk writes.
- Page size max 25 per tool call (GLEIF itself allows up to 200); relationship children max 25; `page` 1-10000; `query` ≤200 characters.
- Live-verified 2027-01-02: legalName filter (Apple Inc. → `HWUPKR0MPOU8FGXBT394` first), encoded/literal brackets, record field layout (`entity.*`, `registration.*`, `attributes.conformityFlag`), parent 404 semantics and child pagination. See `entity_status` for the exact probe notes.

## Settings

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `request_timeout_seconds` | int | 20 | Per-request timeout, clamped 5-120. |

Set with `eva config set --force plugins.entries.entity-desk.settings.request_timeout_seconds 30`.

## Caveats

- An LEI is not a company register: it does not prove good standing, ownership, authority or solvency.
- Only entities that obtained an LEI appear; absence from search does not prove an entity does not exist.
- Verify `entity_status`, `registration_status`, renewal dates and relationships on the live record before relying on them.

## Platform and tests

Pure stdlib Python; works on NetBSD, FreeBSD, Linux, macOS and Windows (no platform-specific code, no extra dependencies). Offline tests:

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/entity-desk/tests -q
```
