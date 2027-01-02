# Open Data Explorer

Generic dataset discovery across public open-data portals for Eva — a first-party plugin
in the `AkitaLabsInc/eva-market` monorepo.

- **Tools** (toolset `open-data-explorer`): `odx_status`, `odx_search`, `odx_dataset`
- **CLI**: `eva open-data status | search QUERY | dataset PORTAL ID`
- **Platforms**: CKAN, Socrata, ArcGIS Hub, Data.gov Catalog API v4
- **Requires**: Eva `>=1.1.0`; Python standard library only

## Install

```bash
eva plugins install open-data-explorer --enable
```

No API key is needed for the CKAN/Socrata/ArcGIS portals. The built-in `data-gov`
portal uses the Data.gov Catalog API v4 with `DEMO_KEY` by default (rate-limited); set
`DATA_GOV_API_KEY` or the `datagov_api_key` setting for higher limits.

## Built-in portals

| id | Platform | Portal URL | API base used |
|---|---|---|---|
| `open-canada` | CKAN | https://open.canada.ca/data | `{url}/api/3/action` |
| `data-gov-uk` | CKAN | https://data.gov.uk | `https://ckan.publishing.service.gov.uk/api/3/action` |
| `data-gov` | Data.gov v4 | https://catalog.data.gov | `https://api.gsa.gov/technology/datagov/v4` |
| `data-europa` | CKAN | https://data.europa.eu | `https://data.europa.eu/api/hub/search/ckan` |
| `ontario` | CKAN | https://data.ontario.ca | `{url}/api/3/action` |
| `toronto` | CKAN | https://open.toronto.ca | `https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action` |

`data-europa` dataset landing links use `/data/datasets/{id}`.

Endpoint notes (verified against the live portals at build time):

- `data.gov.uk` redirects its `/api/3/action` path to
  `ckan.publishing.service.gov.uk`; the plugin calls that canonical CKAN host directly.
- `data.europa.eu` is no longer a plain CKAN portal, but exposes a CKAN-compatible
  endpoint at `/api/hub/search/ckan` (`package_search`, `package_show`).
- `open.toronto.ca`'s public site is backed by a CKAN API on the
  `ckan0.cf.opendata.inter.prod-toronto.ca` host; the portal URL stays
  `https://open.toronto.ca` for provenance links.
- `catalog.data.gov` is **no longer a CKAN portal** (legacy `/api/3/action` returns 404).
  It is mapped to the Data.gov Catalog API v4 at
  `https://api.gsa.gov/technology/datagov/v4/search` with an `X-Api-Key` header
  (`DEMO_KEY` or `datagov_api_key` / `DATA_GOV_API_KEY`).
- The ArcGIS Hub template uses `https://hub.arcgis.com/api/v3/datasets?q=&page[size]=`.
  Esri's v3 dataset API now returns HTTP 410; on 410 the plugin automatically retries the
  Hub OGC Search API (`/api/search/v1/collections/all/items?q=&limit=`) and normalizes
  its GeoJSON features.

## Portal override setting

`portals` is a JSON list setting that replaces the built-in list. Entries are either
https base URL strings (treated as CKAN) or objects:

```json
[
  {"id": "socrata", "name": "Socrata Open Data Network", "url": "https://api.us.socrata.com", "platform": "socrata", "api_base": "https://api.us.socrata.com/api/catalog/v1"},
  {"id": "arcgis", "name": "ArcGIS Hub", "url": "https://hub.arcgis.com", "platform": "arcgis"},
  {"id": "my-ckan", "url": "https://data.example.org", "platform": "ckan", "api_base": "https://data.example.org/api/3/action", "dataset_path": "/dataset/{name}"}
]
```

```bash
eva config set --force plugins.entries.open-data-explorer.settings.portals '[{"id":"socrata","url":"https://api.us.socrata.com","platform":"socrata"}]'
```

Portal object fields: `id` (optional, derived from host), `name`, `url` (required,
https), `platform` (`ckan` default, `socrata`, `arcgis`, `datagov`), `api_base`
(optional, https), `dataset_path` (optional landing-page template using `{name}`/`{id}`).
Every URL must be https, public (no localhost/private IP literal), without credentials
or non-standard ports; invalid configuration returns `invalid_portals_config`.

## Tools

### `odx_status`

No arguments. Lists configured portals, platforms, API bases, hosts and the allowlist:

```json
{
  "ok": true,
  "count": 6,
  "portals": [
    {"id": "open-canada", "name": "Open Government Canada", "platform": "ckan",
     "url": "https://open.canada.ca/data", "api_base": "https://open.canada.ca/data/api/3/action",
     "hosts": ["open.canada.ca"]}
  ],
  "allowlist_hosts": ["…"],
  "platforms_supported": ["ckan", "socrata", "arcgis", "datagov"],
  "settings": {"portals_overridden": false, "request_timeout_seconds": 15,
               "limit_default": 10, "limit_max": 50, "datagov_key_source": "default:DEMO_KEY"}
}
```

### `odx_search`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `query` | string | required | Dataset keywords (max 200 chars, non-blank) |
| `portal` | string \| null | `null` | Optional portal id, name, base URL or configured host; omit to search all |
| `limit` | int 1–50 | `10` | Maximum results in the merged list |

Each selected portal is queried with up to `limit` rows:

- CKAN: `GET {api_base}/package_search?q=<query>&rows=<limit>`
- Socrata: `GET {api_base}?q=<query>&limit=<limit>`
- ArcGIS Hub: `GET {api_base}?q=<query>&page[size]=<limit>` (fallback OGC Search on 410)
- Data.gov v4: `GET {api_base}/search?q=<query>&per_page=<limit>` with `X-Api-Key`

Results are merged round-robin across portals and capped at `limit`. Return shape:

```json
{
  "ok": true,
  "query": "water",
  "limit": 10,
  "count": 10,
  "truncated": true,
  "sources": [
    {"portal": "open-canada", "name": "Open Government Canada", "platform": "ckan",
     "url": "https://open.canada.ca/data", "contributed": 2, "fetched": 10,
     "total": 9316, "error": null}
  ],
  "results": [
    {
      "id": "…", "name": "…", "title": "…", "description": "…",
      "portal": "open-canada", "portal_name": "Open Government Canada",
      "platform": "ckan", "portal_url": "https://open.canada.ca/data",
      "url": "https://open.canada.ca/data/dataset/…",
      "formats": ["CSV", "GEOJSON"],
      "license": "Open Government Licence - Canada",
      "license_url": "https://…",
      "organization": "…", "metadata_modified": "…", "tags": ["…"]
    }
  ],
  "provider": "Open data portal APIs"
}
```

- **Provenance** on every result: `portal` (id), `portal_name`, `platform`,
  `portal_url`, and `url` (dataset landing page); `formats` and `license` /
  `license_url` are extracted from portal metadata (licence may be `null` when the
  portal does not publish one). Descriptions are clipped to 400 characters; tags max 12;
  formats normalized (uppercase, deduped, max 15).
- **Partial failures**: when multiple portals are searched, a failing portal is recorded
  in `sources[].error` while other results still return. If every portal fails the tool
  returns `ToolError` with reason `all_sources_failed`; a single requested portal's
  failure is returned directly.
- **Portal validation**: `portal` is matched by id, name, exact base URL, or host of a
  configured portal. Arbitrary URLs, http URLs, credentials and unknown hosts are
  refused with `portal_not_allowed`; the request URL is always rebuilt from the
  configured `api_base`, never from the selector text.

### `odx_dataset`

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `portal` | string | required | Configured CKAN portal id, base URL or host |
| `id` | string | required | CKAN dataset id or name |

Calls `GET {api_base}/package_show?id=<id>` on CKAN portals only. Other platforms return
`ToolError` with reason `unsupported_platform`. Returns:

```json
{
  "ok": true,
  "id": "…", "name": "…", "title": "…",
  "description": "…", "description_truncated": false,
  "portal": "open-canada", "portal_name": "…", "platform": "ckan",
  "portal_url": "https://open.canada.ca/data", "url": "https://open.canada.ca/data/dataset/…",
  "formats": ["CSV", "GEOJSON"],
  "license": "…", "license_id": "…", "license_url": "https://…",
  "organization": "…", "metadata_created": "…", "metadata_modified": "…",
  "tags": ["…"],
  "resource_count": 3,
  "resources": [{"name": "…", "format": "CSV", "url": "https://…", "size": 1234, "description": "…"}],
  "resources_truncated": false,
  "provider": "CKAN"
}
```

Description is clipped to 4000 chars (`description_truncated`), resources are capped at
100 (`resources_truncated`), resource descriptions at 300 chars. Unknown datasets return
`not_found`; blank/oversized ids return `invalid_dataset_id`.

## CLI

```bash
eva open-data                                                           # usage
eva open-data status [--json]
eva open-data search "water quality" [--portal open-canada] [--limit 10] [--json]
eva open-data dataset open-canada water-quality [--json]
```

Errors exit `1` with an `✗ …` line.

## Settings and keys

| Setting | Default | Meaning |
|---|---|---|
| `portals` | `""` | Optional JSON list overriding built-in portals |
| `request_timeout_seconds` | `15` | Per-request timeout per portal call (5–120) |
| `datagov_api_key` | `DEMO_KEY` | Key for the Data.gov Catalog API v4 (setting → `DATA_GOV_API_KEY` env/secret → `DEMO_KEY`) |

Keys are never logged or returned by `odx_status`; only the key source is shown. The
Data.gov key is sent as the `X-Api-Key` header and redacted from error messages. Plugin
settings live in `config.yaml` in plain text — prefer `DATA_GOV_API_KEY` in the
environment or profile `.env` for a real key.

## Security, privacy and disclosure

- **Allowlist / SSRF guard**: every portal URL and `api_base` must be https on a public
  host (no localhost, `.local`/`.internal`, private IP literals, credentials or
  non-standard ports). Portal selectors are validated against the configured allowlist;
  request URLs are built only from configured bases plus fixed API paths and `urlencode`d
  parameters. Redirects are followed only to https URLs on the same configured hosts.
- **Network**: read-only HTTPS GET requests to configured portal hosts only, via stdlib
  `urllib` with explicit timeout and body cap. No telemetry, no subprocesses, no
  background jobs, no self-updating, nothing written to disk.
- **Data sent**: the search query/dataset id (and the Data.gov API key) are sent only to
  the selected portal(s) when a tool is called.
- **Licences and terms**: dataset metadata is as published by each portal and may be
  stale or incomplete. `license`/`license_url` and `organization` are extracted from the
  portal response and can be `null`; **always check the dataset's own licence and the
  portal's terms before using or redistributing data**, and attribute the publisher.
- **No bulk harvesting**: `limit` is capped at 50 and each portal is asked for at most
  one page; this plugin is for discovery, not mass downloads.

## Tests

Fully offline (fake fetcher replaces `store.fetch_json`; `urllib.request.build_opener`
and the redirect handler are tested without network; no subprocesses):

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/open-data-explorer/tests -q
```

Coverage: manifest/CLI registration, default and overridden portal configuration, invalid
portal config validation, allowlist resolution and refusal of arbitrary/http URLs, CKAN
search normalization and error modes, multi-portal round-robin merge and partial/total
failure reporting, Socrata normalization, ArcGIS v3 success and 410 OGC fallback,
Data.gov v4 normalization and key handling/redaction, CKAN dataset metadata with
description/resource caps and not-found/unsupported-platform errors, redirect guard,
transport allowlist/redaction, `ToolError` returns, TestHost tool calls and CLI
output/exit codes.

## Platform notes

Pure Python standard library; no OS-specific code. Works on Linux, macOS, Windows,
FreeBSD, NetBSD and Adamantium. Tested on NetBSD with Python 3.14.

## Files

| File | Role |
|---|---|
| `__init__.py` | `Plugin()` object and tool declarations |
| `tools.py` | `ToolParams` models and handlers returning `ToolError` |
| `store.py` | Portal config/allowlist, platform clients, normalization, stdlib HTTP |
| `cli.py` | `eva open-data …` formatting |
| `tests/` | Offline tests and test support module |
