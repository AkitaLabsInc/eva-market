# carib-open-data

Eva plugin `carib-open-data` — federated search across Caribbean open-data portals with a
built-in registry, portal adapters and provenance on every result. Toolset
`carib-open-data`: `carib_status`, `carib_portals`, `carib_search`, `carib_dataset`.
CLI: `eva carib status|portals|search|dataset`.

## Portals and adapter status (probed 2027-01-02)

| Id | Portal | Adapter | Status |
|---|---|---|---|
| `jm` | [Jamaica Open Data Portal](https://data.gov.jm/) | `dkan` | **Verified live.** `GET /api/1/search?fulltext=...&page-size=...` and `GET /api/1/metastore/schemas/dataset/items/{id}?show-reference-ids=false` returned HTTP 200. Drupal JSON:API also exists at `/jsonapi` (`node--data` bundle), but DKAN is the canonical dataset API. |
| `bb` | [Barbados Geoportal](https://geoportal-bds-lsdept.hub.arcgis.com/) | `arcgis` | **Verified live.** ArcGIS Hub Search API `GET /api/search/v1/collections/dataset/items?q=...&limit=...` and item detail returned HTTP 200 (catalogue: 10 datasets). `hub.arcgis.com/api/v3/datasets` is retired (HTTP 410). |
| `tt` | [Data.gov.tt](https://data.gov.tt/) | `link_only` (default) | **Unverified / link-only.** The site is a Next.js frontend over CKAN; `GET /api/3/action/package_search` returned HTTP 404 on 2027-01-02 and the site was intermittently slow. Override to `ckan` if a public API path is confirmed. |
| `bs` | [Bahamas Open Data](https://www.bahamasopendata.com/) | `link_only` | **No API found.** Independent Next.js civic data platform; `/export` 301-redirects to the homepage and no CKAN/Socrata/ArcGIS/JSON API was found. |
| `caricom` | [CARICOM Statistics](https://statistics.caricom.org/available-datasets/) | `link_only` | **Directory only.** No confirmed public API. |

Adapters implemented: `ckan` (`package_search`, `package_show`), `dkan` (search + metastore
detail), `drupal_jsonapi` (`/jsonapi/node/{bundle}` with `filter[title][operator]=CONTAINS`
— best-effort, bundle configurable, not live-verified), `arcgis` (ArcGIS Hub Search API
v1) and `link_only`.

## Tools

- `carib_status` — registry, adapters and settings summary (no network).
- `carib_portals(include_disabled=false)` — full portal entries with verification notes.
- `carib_search(query, portal?, limit=10)` — fans out to enabled searchable portals and
  returns normalized results `{portal, id, title, url, formats, updated, licence,
  description}` plus `portal_links` for link-only portals and `errors` for failed portals.
- `carib_dataset(portal, id)` — detail for CKAN / DKAN / Drupal JSON:API / ArcGIS Hub
  items (resources, tags, publisher, licence).

## Settings

- `portals_json` — JSON object keyed by portal id overriding `adapter`, `api_base`,
  `homepage`, `link_search_url`, `collection`, `bundle`, `enabled`, `name` or `notes`.
  Example: `{"tt":{"adapter":"ckan","api_base":"https://data.gov.tt"}}`.
- `allowed_hosts` — comma-separated hostnames (or JSON list) allowed in addition to each
  portal's built-in host for overridden `api_base` values.
- `timeout_seconds` — per-request timeout, default 20 (1–60).

## CLI

```
eva carib status [--json]
eva carib portals [--include-disabled] [--json]
eva carib search <query> [--portal ID] [--limit N] [--json]
eva carib dataset <portal> <id> [--json]
```

## Behaviour and safety

- HTTPS only; fixed registry base URLs (portal tool arguments never choose a URL).
  Overridden bases must be HTTPS on the portal's built-in host or in `allowed_hosts`.
- No API keys, credentials, telemetry, cache or subprocesses. Per-request timeout and a
  6 MB response cap; redirects are refused.
- Per-portal failures are collected in `errors`; all-portal failure returns a `ToolError`.
- Licences belong to each portal and dataset; `licence` is passed through as published
  (DKAN `license`, CKAN `license_title`/`license_id`, ArcGIS `license`/`licenseInfo`).
  Check the portal's terms before reuse.

## Tests

Offline only (fake fetcher injected into the store / monkeypatched `urllib_fetch`):

```
cd /srv/eva-agent && uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/carib-open-data/tests -q
```
